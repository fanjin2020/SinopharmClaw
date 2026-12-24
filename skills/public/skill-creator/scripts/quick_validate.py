#!/usr/bin/env python3
"""
Quick validation script for skills - minimal version
"""

import sys
import re
import yaml
from pathlib import Path

def validate_skill(skill_path):
    """Basic validation of a skill"""
    skill_path = Path(skill_path)

    # 检查 SKILL.md 存在
    skill_md = skill_path / 'SKILL.md'
    if not skill_md.exists():
        return False, "SKILL.md not found"

    # 读取并验证前置事项。 ``utf-8-sig`` 解码平原 UTF -8)
    # 不变并去除 Windows 编辑器预开的 BOM,相匹配运行时 parser.
    try:
        content = skill_md.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        return False, "SKILL.md is not valid UTF-8"
    if not content.startswith('---'):
        return False, "No YAML frontmatter found"

    # 提取前题。 允许在分隔符上后方显示空白， 如运行时后端
    # /包装/病情/鹿群/技能/frontmatter.py.
    match = re.match(r'^---[ \t]*\n(.*?)\n---[ \t]*(?:\n|$)', content, re.DOTALL)
    if not match:
        return False, "Invalid frontmatter format"

    frontmatter_text = match.group(1)

    # 解析 YAML 前题
    try:
        frontmatter = yaml.safe_load(frontmatter_text)
        if not isinstance(frontmatter, dict):
            return False, "Frontmatter must be a YAML dictionary"
        # YAML 允许非字符串密钥。 下游验证需要字符串。
        frontmatter = {str(key): value for key, value in frontmatter.items()}
    except yaml.YAMLError as e:
        return False, f"Invalid YAML in frontmatter: {e}"

    # 定义允许的属性。保持此特性与运行时后端/包装/病情/鹿
    # 群/技能/frontmatter.py 和外地规则，如
    # 后端/包装/痛苦/鹿群/技能/validation.py:
    # 一种技能，即运行时接受的，在包装之前，不得在此拒绝。
    ALLOWED_PROPERTIES = {
        'name', 'description', 'license', 'allowed-tools', 'argument-hint',
        'required-secrets', 'secrets-autonomous', 'metadata', 'compatibility',
        'version', 'author',
    }

    # 检查出乎意料的属性( 不包括元数据下的嵌入键)。
    unexpected_keys = set(frontmatter.keys()) - ALLOWED_PROPERTIES
    if unexpected_keys:
        return False, (
            f"Unexpected key(s) in SKILL.md frontmatter: {', '.join(sorted(unexpected_keys))}. "
            f"Allowed properties are: {', '.join(sorted(ALLOWED_PROPERTIES))}"
        )

    # 检查需要的字段
    if 'name' not in frontmatter:
        return False, "Missing 'name' in frontmatter"
    if 'description' not in frontmatter:
        return False, "Missing 'description' in frontmatter"

    # 提取用于验证的名称
    name = frontmatter.get('name', '')
    if not isinstance(name, str):
        return False, f"Name must be a string, got {type(name).__name__}"
    name = name.strip()
    if not name:
        return False, "Name cannot be empty"
    # 检查命名会议( kebab- case: 有连字符的小写)
    if not re.match(r'^[a-z0-9-]+$', name):
        return False, f"Name '{name}' should be kebab-case (lowercase letters, digits, and hyphens only)"
    if name.startswith('-') or name.endswith('-') or '--' in name:
        return False, f"Name '{name}' cannot start/end with hyphen or contain consecutive hyphens"
    # 检查名称长度( 最大每 spec 有64个字符)
    if len(name) > 64:
        return False, f"Name is too long ({len(name)} characters). Maximum is 64 characters."

    # 提取和验证说明
    description = frontmatter.get('description', '')
    if not isinstance(description, str):
        return False, f"Description must be a string, got {type(description).__name__}"
    description = description.strip()
    if not description:
        return False, "Description cannot be empty"
    # 检查角括号
    if '<' in description or '>' in description:
        return False, "Description cannot contain angle brackets (< or >)"
    # 请检查access-date=中的日期值 (帮助) 描述长度(每个字符最多1024个)
    if len(description) > 1024:
        return False, f"Description is too long ({len(description)} characters). Maximum is 1024 characters."

    # 运行时验证器不检查 `compatibility` ( export.py,
    # 只强制检查，因此这个脚本决不能拒绝运行时所接受的价值观。

    # 验证与运行时发音相同的允许工具(后端/包装/
    # 发音/鹿流/技能/ parser.py ).
    allowed_tools = frontmatter.get('allowed-tools')
    if allowed_tools is not None:
        if isinstance(allowed_tools, str):
            depth = 0
            quote = None
            escaped = False
            for char in allowed_tools:
                if escaped:
                    escaped = False
                    continue
                if char == '\\':
                    escaped = True
                    continue
                if quote is not None:
                    if char == quote:
                        quote = None
                    continue
                if char in {'"', "'"}:
                    quote = char
                    continue
                if char == '(':
                    depth += 1
                elif char == ')':
                    if depth == 0:
                        return False, "allowed-tools contains an unmatched closing parenthesis"
                    depth -= 1
            if quote is not None:
                return False, "allowed-tools contains an unclosed quote"
            if depth > 0:
                return False, "allowed-tools contains an unclosed parenthesized pattern"
        elif isinstance(allowed_tools, list):
            for item in allowed_tools:
                if not isinstance(item, str):
                    return False, "allowed-tools must contain only strings"
                if not item.strip():
                    return False, "allowed-tools cannot contain empty tool names"
        else:
            return False, "allowed-tools must be a space-separated string or list of strings"

    # 验证 Sinopharm -形状相同的特定声明运
    # 行时验证器执行，因此在包装前出现畸形技能故障。
    required_secrets = frontmatter.get('required-secrets')
    if required_secrets is not None and not isinstance(required_secrets, list):
        return False, "required-secrets must be a list"
    if required_secrets is not None:
        for item in required_secrets:
            if isinstance(item, dict) and not isinstance(item.get('optional', False), bool):
                if item.get('name') is None:
                    return False, "required-secrets entry without a name has an optional field that must be a boolean"
                return False, f"required-secrets entry {item.get('name')!r} optional must be a boolean"

    secrets_autonomous = frontmatter.get('secrets-autonomous')
    if secrets_autonomous is not None and not isinstance(secrets_autonomous, bool):
        return False, "secrets-autonomous must be a boolean"

    return True, "Skill is valid!"

if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("Usage: python quick_validate.py <skill_directory>")
        sys.exit(1)
    
    valid, message = validate_skill(sys.argv[1])
    print(message)
    sys.exit(0 if valid else 1)
