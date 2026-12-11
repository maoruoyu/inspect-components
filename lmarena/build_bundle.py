#!/usr/bin/env python3
"""把 skill 文件夹打包成「可粘贴 / 可上传」的上下文，供没有文件系统访问能力的宿主使用（如 LMArena）。

产物：
  dist/bundle-core.txt   最小规则集（SKILL.md + 精简提示词）
  dist/bundle-lite.txt   完整规则（+ references + 代码索引 + 提示词清单），推荐
  dist/bundle-full.txt   全部文本（含脚本源码），仅给长上下文模型
  dist/chunks/           按 6000 字符切片的片段，逐条粘贴用
  dist/pages/            bundle-lite 的逐页 PNG，只能传图片时使用
  dist/manifest.json     文件清单、字符数、token 估算

用法：
  python build_bundle.py --root .. --out dist --mode lite
  python build_bundle.py --root .. --out dist --mode lite --pages
"""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

TEXT_EXT = {'.md', '.txt', '.py', '.yml', '.yaml', '.svg', '.json', '.csv'}
SKIP_DIRS = {'.git', 'dist', '__pycache__', '.venv', 'venv', 'node_modules', '.idea', '.vscode'}
CJK = re.compile(r'[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]')


def cjk_ratio(text):
    if not text:
        return 0.0
    return len(CJK.findall(text)) / len(text)


def est_tokens(text):
    """粗估 token：中文约 1.6 字/token，英文代码约 3.5 字符/token。"""
    cjk = len(CJK.findall(text))
    other = len(text) - cjk
    return int(cjk / 1.6 + other / 3.5)


def read_text(path):
    return path.read_text(encoding='utf-8-sig', errors='replace')


def section(title, path_label, body, note=''):
    head = f'\n\n===== {title} =====\n文件：{path_label}\n'
    if note:
        head += note.strip() + '\n'
    head += '----- 开始 -----\n'
    return head + body.rstrip() + '\n----- 结束 -----\n'


def code_index(files, root):
    """只列模块说明、类与函数签名，替代整份源码。"""
    out = ['每个脚本的职责与公开入口如下；这里是索引，不含完整实现。']
    for path in files:
        rel = path.relative_to(root).as_posix()
        text = read_text(path)
        doc = ''
        m = re.search(r'^\s*(?:"""|\'\'\')(.+?)(?:"""|\'\'\')', text, re.S | re.M)
        if m:
            doc = ' '.join(m.group(1).split())[:160]
        entries = []
        for line in text.splitlines():
            m = re.match(r'^(?:class|def|async def)\s+([A-Za-z_][\w]*)', line)
            if m:
                entries.append(line.rstrip()[:110])
        out.append(f'\n## {rel}（{len(text.splitlines())} 行）')
        if doc:
            out.append('说明：' + doc)
        if entries:
            out.append('入口：\n' + '\n'.join('  ' + e for e in entries[:40]))
            if len(entries) > 40:
                out.append(f'  …另有 {len(entries) - 40} 个')
    return '\n'.join(out)


def build(root, mode):
    files = sorted(
        (p for p in root.rglob('*')
         if p.is_file() and p.suffix.lower() in TEXT_EXT
         and not any(part in SKIP_DIRS for part in p.relative_to(root).parts)),
        key=lambda p: p.relative_to(root).as_posix())

    rel = lambda p: p.relative_to(root).as_posix()
    skill = root / 'SKILL.md'
    refs = [p for p in files if rel(p).startswith('references/')]
    scripts = [p for p in files if rel(p).startswith('scripts/') and p.suffix == '.py']
    prompts = [p for p in files if '/prompts/' in rel(p)]
    extras = [p for p in files if rel(p) in {'agents/openai.yaml', 'scripts/config.example.yml'}]

    parts = []
    parts.append(section(
        '00 使用说明', '(自动生成)',
        '这是一份文件夹快照，按「===== 标题 =====」分隔，每个文件用「----- 开始/结束 -----」包围。\n'
        '收到后请先回述：你收到哪些文件、各自作用，再开始干活。\n'
        '你没有文件系统与代码执行能力：不要声称已运行脚本、已生成 xlsx、已计算哈希；一切结论只能基于本快照的文字与用户上传的图片。\n'
        '规则冲突时以 01 SKILL.md 为准，03 详细规则为补充。'))

    if skill.is_file():
        parts.append(section('01 SKILL.md（主规则）', 'SKILL.md', read_text(skill)))

    prompt = root / 'lmarena' / 'system-prompt.md'
    if prompt.is_file():
        parts.append(section('02 精简执行提示词', 'lmarena/system-prompt.md', read_text(prompt)))

    if mode == 'core':
        return '\n'.join(parts), files

    parts.append(section('03 详细规则（references）', 'references/*.md',
                         '\n'.join(section(rel(p), rel(p), read_text(p)) for p in refs) or '（无）'))
    parts.append(section('04 代码索引（不含源码）', 'scripts/**/*.py（索引）', code_index(scripts, root)))
    parts.append(section('05 提示词清单', 'scripts/runtime/prompts/*.txt',
                         '\n'.join(f'- {rel(p)}（{p.stat().st_size} 字节）' for p in prompts) or '（无）'))

    if mode == 'lite':
        return '\n'.join(parts), files

    parts.append(section('06 配置与元数据', 'agents/openai.yaml, scripts/config.example.yml',
                         '\n'.join(section(rel(p), rel(p), read_text(p)) for p in extras) or '（无）'))
    parts.append(section('07 脚本源码', 'scripts/**/*.py（完整）',
                         '\n'.join(section(rel(p), rel(p), read_text(p)) for p in scripts)))
    parts.append(section('08 其余文本', 'prompts/*.txt 等',
                         '\n'.join(section(rel(p), rel(p), read_text(p))
                                   for p in prompts + [p for p in files if p not in refs + scripts + prompts + extras]
                                   ) or '（无）'))
    return '\n'.join(parts), files


def chunk(text, limit):
    """按「文件边界」切片，单片不超过 limit 字符；单片过大时退回按段落切。"""
    blocks = re.split(r'(?=\n\n===== )', text)
    out, cur = [], ''
    for block in blocks:
        if len(block) > limit:
            for para in re.split(r'(?<=\n)\n', block):
                while len(para) > limit:
                    out.append(cur + para[:limit])
                    cur, para = '', para[limit:]
                if len(cur) + len(para) > limit:
                    out.append(cur)
                    cur = ''
                cur += para
            continue
        if len(cur) + len(block) > limit:
            out.append(cur)
            cur = ''
        cur += block
    if cur.strip():
        out.append(cur)
    return out


def render_png(text, outdir, title='inspect-components skill'):
    from PIL import Image, ImageDraw, ImageFont
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    for old in outdir.glob('*.png'):
        old.unlink()

    font_path = next((p for p in ('C:/Windows/Fonts/msyh.ttc', 'C:/Windows/Fonts/simsun.ttc',
                                  'C:/Windows/Fonts/arialuni.ttf') if Path(p).is_file()), None)
    if not font_path:
        print('找不到中文字体，跳过 PNG', file=sys.stderr)
        return []
    size, lh, w, h, m = 20, 30, 1240, 1754, 56
    font = ImageFont.truetype(font_path, size)
    small = ImageFont.truetype(font_path, 15)
    max_w = w - 2 * m

    def wrap(line):
        if not line:
            return ['']
        rows, cur = [], ''
        for ch in line:
            if font.getlength(cur + ch) <= max_w:
                cur += ch
            else:
                rows.append(cur)
                cur = ch
        rows.append(cur)
        return rows

    lines = []
    for raw in text.splitlines():
        lines.extend(wrap(raw.expandtabs(4)))

    per_page = (h - 2 * m - 40) // lh
    pages = [lines[i:i + per_page] for i in range(0, len(lines), per_page)] or [['']]
    made = []
    for number, page in enumerate(pages, 1):
        img = Image.new('RGB', (w, h), 'white')
        draw = ImageDraw.Draw(img)
        y = m
        for line in page:
            draw.text((m, y), line, font=font, fill=(20, 20, 20))
            y += lh
        draw.line((m, h - m - 26, w - m, h - m - 26), fill=(200, 200, 200))
        draw.text((m, h - m - 20), f'{title} · {number}/{len(pages)}', font=small, fill=(120, 120, 120))
        path = outdir / f'page-{number:03d}.png'
        img.save(path)
        made.append(path)
    return made


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--root', default='..')
    ap.add_argument('--out', default='dist')
    ap.add_argument('--mode', default='lite', choices=['core', 'lite', 'full'])
    ap.add_argument('--chunk-chars', type=int, default=6000)
    ap.add_argument('--pages', action='store_true', help='额外渲染 lite bundle 的逐页 PNG')
    args = ap.parse_args()

    root = Path(args.root).resolve()
    out = Path(args.out)
    if not out.is_absolute():
        out = (Path(__file__).resolve().parent / out)
    out.mkdir(parents=True, exist_ok=True)

    manifest = {'root': str(root), 'bundles': {}, 'files': []}
    for mode in ('core', 'lite', 'full'):
        text, files = build(root, mode)
        path = out / f'bundle-{mode}.txt'
        path.write_text(text, encoding='utf-8')
        manifest['bundles'][mode] = {'file': path.name, 'chars': len(text),
                                     'tokens_est': est_tokens(text),
                                     'cjk_ratio': round(cjk_ratio(text), 3)}
        if mode == 'lite':
            manifest['files'] = [
                {'path': p.relative_to(root).as_posix(), 'bytes': p.stat().st_size,
                 'sha256': hashlib.sha256(p.read_bytes()).hexdigest()[:16]} for p in files]

    lite = (out / 'bundle-lite.txt').read_text(encoding='utf-8')
    pieces = chunk(lite, args.chunk_chars)
    cdir = out / 'chunks'
    cdir.mkdir(exist_ok=True)
    for old in cdir.glob('*.txt'):
        old.unlink()
    for i, piece in enumerate(pieces, 1):
        head = f'【片段 {i}/{len(pieces)}】inspect-components skill 文件夹内容，按顺序拼接。\n'
        if i > 1:
            head += f'（承接片段 {i - 1} 末尾，不要重复已收到的内容。）\n'
        (cdir / f'chunk-{i:02d}.txt').write_text(head + piece, encoding='utf-8')
    manifest['chunks'] = {'count': len(pieces), 'chars_each': [len(p) for p in pieces]}

    if args.pages:
        made = render_png(lite, out / 'pages')
        manifest['pages'] = {'count': len(made), 'files': [p.name for p in made]}

    (out / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')

    print(json.dumps({k: v for k, v in manifest.items() if k != 'files'}, ensure_ascii=False, indent=2))
    print('files:', len(manifest['files']))


if __name__ == '__main__':
    main()
