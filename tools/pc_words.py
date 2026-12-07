"""Prompt word lists per language: corrections (pc_waste.py) and directives (pc_handoff.py). Import only (no CLI).

  import pc_words
  pc_words.regex('fix')         compiled regex of every enabled language (+ the project's extra patterns)

Kinds: fix (a prompt redoing / correcting the last step), strong_fix (an explicit "that's wrong"), directive (a prompt that
sets a rule for the rest of the session). Languages: config `words.languages` of .claude/promptclever.json (default: every
language below); config `words.extra.<kind>`: list of extra regex alternatives (any language). A language not listed
here: put its words in `words.extra`.
"""
import re

import pc_config

WORDS = {
    'en': {
        'fix': [r"replace (?:it )?with", r"change (?:it )?to", r'redo', r'revert', r'undo', r'still (?:broken|wrong|fails?|missing)',
                r'not (?:right|correct|enough)', r'instead', r"don'?t", r'missing'],
        'strong_fix': [r"that'?s (?:wrong|not it)", r'not what I', r'next time', r'wrong again', r'you misunderstood',
                       r'(?:is|was) incorrect'],
        'directive': [r'remember', r'always', r'never', r'from now on', r"don'?t", r'do not', r'by default', r'make sure',
                      r'going forward'],
    },
    'vi': {
        'fix': [r'thay bằng', r'đổi (?:thành|lại|sang)', r'sửa lại', r'làm lại', r'bỏ (?:cái|dòng|phần|đi)', r'đừng', r'ngược lại',
                r'vẫn (?:còn|chưa|lỗi|bị|sai)', r'chưa đúng', r'chưa đủ', r'thiếu'],
        'strong_fix': [r'sai rồi', r'không phải vậy', r'không phải thế', r'nhầm rồi', r'làm sai', r'hiểu sai', r'lần sau'],
        # plain "luôn" ("làm luôn" = right away) excluded
        'directive': [r'nhớ', r'luôn luôn', r'luôn (?:dùng|phải|là|giữ)', r'đừng', r'không được', r'không phải', r'sai rồi',
                      r'lỗi logic', r'lần sau', r'thống nhất', r'từ (?:giờ|nay)', r'mặc định', r'bao giờ'],
    },
}


def alternatives(kind):
    langs = pc_config.get('words.languages', None) or list(WORDS)
    out = [w for lang in langs for w in WORDS.get(lang, {}).get(kind, [])]
    return out + list(pc_config.get(f'words.extra.{kind}', None) or [])


def regex(kind):
    """Whole-word match of any alternative, case-insensitive; a kind with no word never matches."""
    alts = alternatives(kind)
    return re.compile(r'(?<!\w)(?:' + '|'.join(alts) + r')(?!\w)' if alts else r'(?!)', re.I)
