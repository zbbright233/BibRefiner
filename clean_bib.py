#!/usr/bin/env python3
"""
参考文献清理与LaTeX引用更新自动化脚本 (V3 - 智能防冲突版)

改进点：
1. 优先保护：如果原本的 Key 已经符合标准（Author+Year），优先保留，防止被错误条目抢占。
2. 彻底分离：根据 Author 字段重新计算 Key，确保 Wolf 的文章会变成 Wolf2014，Lu 的文章变成 Lu2014。
3. 安全写入：生成 *_new.tex 文件，不修改原文件。
"""

import re
import os
import sys
import json
from datetime import datetime
from dataclasses import dataclass, field
from typing import Dict, List, Set, Tuple
import argparse
import logging

# 尝试导入bibtexparser
try:
    import bibtexparser
    from bibtexparser.bparser import BibTexParser
    from bibtexparser.bwriter import BibTexWriter
    from bibtexparser.bibdatabase import BibDatabase
except ImportError:
    print("错误：未找到bibtexparser库。请运行：pip install bibtexparser")
    sys.exit(1)

# 配置日志
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler('bib_cleanup.log', encoding='utf-8', mode='w'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

@dataclass
class BibEntry:
    entry_type: str
    key: str
    fields: Dict[str, str]

    @property
    def author(self) -> str:
        return self.fields.get('author', '')

    @property
    def title(self) -> str:
        return self.fields.get('title', '')

    @property
    def year(self) -> str:
        return self.fields.get('year', '')

    @property
    def normalized_title(self) -> str:
        # 简单的标题规范化用于查重
        t = self.title.lower()
        t = re.sub(r'[^\w\s]', '', t)
        return ' '.join(t.split())

@dataclass
class CleanupResult:
    total_entries: int = 0
    duplicates_found: int = 0
    keys_renamed: int = 0
    files_created: int = 0
    errors: List[str] = field(default_factory=list)

def extract_author_surname(author_str: str) -> str:
    """提取第一作者姓氏"""
    if not author_str:
        return "Unknown"
    clean_str = author_str.replace('{', '').replace('}', '')
    # 分割多个作者
    authors = re.split(r'\s+and\s+|\s*&\s*', clean_str)
    first_author = authors[0].strip()
    if ',' in first_author:
        return first_author.split(',')[0].strip()
    parts = first_author.split()
    return parts[-1] if parts else "Unknown"

def extract_year(year_str: str) -> str:
    match = re.search(r'\d{4}', year_str)
    return match.group(0) if match else "0000"

def is_key_perfect(entry: BibEntry) -> bool:
    """
    检查当前的 Key 是否已经完美符合 [Surname][Year] 格式 (忽略后缀 a,b,c)
    用于“优先保护”逻辑
    """
    surname = extract_author_surname(entry.author)
    surname = re.sub(r'[^a-zA-Z0-9]', '', surname) # 只留字母
    year = extract_year(entry.year)
    
    expected_prefix = f"{surname}{year}"
    
    # 检查 Key 是否以 AuthorYear 开头
    # 比如 Key="Wolf2014" 或 "Wolf2014a", 且作者是 Wolf, 年份 2014 -> True
    # 比如 Key="Lu2014", 作者是 Wolf -> False
    return entry.key.lower().startswith(expected_prefix.lower())

def generate_ideal_key(entry: BibEntry, existing_keys: Set[str]) -> str:
    """生成理想 Key，自动处理冲突"""
    surname = extract_author_surname(entry.author)
    surname = re.sub(r'[^a-zA-Z0-9]', '', surname)
    year = extract_year(entry.year)
    
    base_key = f"{surname}{year}"
    if len(base_key) < 5: base_key = f"Ref{year}"

    candidate = base_key
    
    # 如果 base_key 已经被占用，或者是为了避免与现有条目冲突
    # 我们不仅要查重，还要看 candidate 是否在 existing_keys 里
    
    suffix_char_code = ord('a') - 1
    
    while candidate in existing_keys:
        suffix_char_code += 1
        if suffix_char_code > ord('z'):
            candidate = f"{base_key}{suffix_char_code - ord('z')}"
        else:
            candidate = f"{base_key}{chr(suffix_char_code)}"
            
    return candidate

def parse_bib_file(filepath: str) -> List[BibEntry]:
    try:
        with open(filepath, 'r', encoding='utf-8') as f:
            parser = BibTexParser(common_strings=True)
            bib_db = bibtexparser.load(f, parser=parser)
        return [BibEntry(e['ENTRYTYPE'], e['ID'], {k.lower():v for k,v in e.items() if k not in ['ENTRYTYPE', 'ID']}) for e in bib_db.entries]
    except Exception as e:
        logger.error(f"解析Bib失败: {e}")
        sys.exit(1)

def find_duplicates(entries: List[BibEntry]) -> Dict[str, List[BibEntry]]:
    groups = {}
    for entry in entries:
        if not entry.title: continue
        gid = f"{entry.normalized_title[:40]}_{extract_year(entry.year)}"
        groups.setdefault(gid, []).append(entry)
    return {k: v for k, v in groups.items() if len(v) > 1}

def process_keys_smartly(entries: List[BibEntry], result: CleanupResult) -> Tuple[Dict[str, str], Set[str]]:
    """
    智能处理 Key：
    1. 查重，合并重复项。
    2. 优先保留已经是正确的 Key。
    3. 重命名错误的 Key。
    """
    key_mapping = {}
    final_keys_set = set() # 最终 Bib 文件里会有的 Key
    merged_keys = set() # 将被删除的条目 Key

    # --- 步骤 1: 处理重复条目 ---
    duplicates = find_duplicates(entries)
    
    # 临时标记：哪些条目是“主条目”（幸存者），哪些是“副本”（牺牲者）
    survivors = set() 
    
    for gid, group in duplicates.items():
        result.duplicates_found += (len(group) - 1)
        
        # 选幸存者策略：优先选 Key 已经是正确的那个
        best_candidate = group[0]
        for candidate in group:
            if is_key_perfect(candidate):
                best_candidate = candidate
                break
        
        survivors.add(best_candidate.key)
        
        # 建立合并映射
        for victim in group:
            if victim.key != best_candidate.key:
                merged_keys.add(victim.key)
                # 暂时指向旧 Key，最后会更新到新 Key
                key_mapping[victim.key] = best_candidate.key 
                logger.info(f"合并重复: {victim.key} -> {best_candidate.key}")

    # --- 步骤 2: 第一轮扫描 - 锁定“原配” ---
    # 只有非重复（或者幸存的重复项）才参与
    entries_to_process = [e for e in entries if e.key not in merged_keys]
    
    # 如果一个条目现在的 Key 已经很完美（符合作者+年份），我们优先把这个坑占上
    # 防止因为处理顺序问题，导致“李鬼”把“李逵”的名字抢了
    for entry in entries_to_process:
        if is_key_perfect(entry):
            final_keys_set.add(entry.key)
            logger.debug(f"保留完美Key: {entry.key}")

    # --- 步骤 3: 第二轮扫描 - 修正错误 Key ---
    temp_rename_map = {}
    
    for entry in entries_to_process:
        original_key = entry.key
        
        # 如果刚才已经在步骤2里锁定了（它是完美的），就不用改了，除非...
        # 等等，如果它是完美的，它已经在 final_keys_set 里了。
        # 但我们还需要检查它是否需要重命名（比如大小写微调，或者为了统一样式）
        # 为了简单，我们对所有条目重新计算 Ideal Key。
        # 关键点：generate_ideal_key 会检查 final_keys_set。
        
        # 这里有个小技巧：如果 entry 本身就是 final_keys_set 里的拥有者，
        # 我们在计算 ideal_key 时要允许它等于它自己。
        
        # 暂时从 set 中移除自己，看看算出来的是什么
        if original_key in final_keys_set:
            final_keys_set.remove(original_key)
            
        ideal_key = generate_ideal_key(entry, final_keys_set)
        
        # 算完放回去
        final_keys_set.add(ideal_key)
        
        if original_key != ideal_key:
            temp_rename_map[original_key] = ideal_key
            result.keys_renamed += 1
            logger.info(f"修正Key: {original_key} -> {ideal_key} (Author: {extract_author_surname(entry.author)})")
        else:
            # Key 没变，或者是原本就完美
            pass

    # --- 步骤 4: 整合映射 ---
    final_mapping = {}
    final_mapping.update(temp_rename_map)
    
    # 处理被合并的条目：它们指向的幸存者可能也改名了
    for old_dup, target_survivor in key_mapping.items():
        if target_survivor in temp_rename_map:
            final_mapping[old_dup] = temp_rename_map[target_survivor]
        else:
            final_mapping[old_dup] = target_survivor
            
    return final_mapping, merged_keys

def write_clean_bib(entries: List[BibEntry], mapping: Dict[str, str], 
                   merged_keys: Set[str], output_file: str):
    db = BibDatabase()
    db.entries = []
    seen_ids = set() # 防止极端情况下的ID重复

    for entry in entries:
        if entry.key in merged_keys:
            continue
        
        new_key = mapping.get(entry.key, entry.key)
        
        if new_key in seen_ids:
            logger.warning(f"跳过ID冲突: {new_key}")
            continue
            
        seen_ids.add(new_key)
        
        bib_dict = {'ENTRYTYPE': entry.entry_type, 'ID': new_key}
        bib_dict.update(entry.fields)
        db.entries.append(bib_dict)

    writer = BibTexWriter()
    writer.indent = '  '
    with open(output_file, 'w', encoding='utf-8') as f:
        f.write(writer.write(db))

def update_latex_files_new_file(key_mapping: Dict[str, str], tex_dir: str, result: CleanupResult):
    if not key_mapping: return
    
    # 匹配 \cite{...} 或 \citet{...} 等
    cite_pattern = re.compile(r'(\\cite[a-zA-Z]*)\{([^}]+)\}')
    
    files = [os.path.join(r, f) for r, d, fs in os.walk(tex_dir) for f in fs if f.endswith('.tex') and not f.endswith('_new.tex')]
    
    for filepath in files:
        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                content = f.read()
            
            def replace_fn(match):
                cmd = match.group(1)
                keys = [k.strip() for k in match.group(2).split(',')]
                new_keys = [key_mapping.get(k, k) for k in keys]
                return f"{cmd}{{{', '.join(new_keys)}}}"
            
            new_content = cite_pattern.sub(replace_fn, content)
            
            base, ext = os.path.splitext(filepath)
            new_path = f"{base}_new{ext}"
            
            with open(new_path, 'w', encoding='utf-8') as f:
                f.write(new_content)
            result.files_created += 1
            logger.info(f"生成: {new_path}")
            
        except Exception as e:
            result.errors.append(f"{filepath}: {e}")

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--bib', default='Biblio/ref.bib')
    parser.add_argument('--tex-dir', default='Tex')
    parser.add_argument('--output', default='Biblio/thesis.bib')
    args = parser.parse_args()

    result = CleanupResult()
    
    if not os.path.exists(args.bib):
        print(f"找不到文件: {args.bib}")
        return

    logger.info("1. 解析 Bib 文件...")
    entries = parse_bib_file(args.bib)
    result.total_entries = len(entries)

    logger.info("2. 智能处理引用键...")
    key_mapping, merged_keys = process_keys_smartly(entries, result)

    logger.info(f"3. 写入新 Bib: {args.output}")
    write_clean_bib(entries, key_mapping, merged_keys, args.output)

    logger.info("4. 生成新 Tex 文件...")
    update_latex_files_new_file(key_mapping, args.tex_dir, result)
    
    with open('key_changes.json', 'w', encoding='utf-8') as f:
        json.dump(key_mapping, f, indent=2)

    print("\n" + "="*50)
    print(f"处理完成！")
    print(f"总条目: {result.total_entries}")
    print(f"发现重复并合并: {result.duplicates_found}")
    print(f"重命名 Key 数量: {result.keys_renamed}")
    print(f"已生成 *_new.tex 文件数: {result.files_created}")
    print(f"查看 key_changes.json 获取详细映射关系")
    print("="*50)

if __name__ == "__main__":
    main()