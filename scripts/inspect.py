#!/usr/bin/env python3
"""Skill entry point; keep configuration and jobs outside the skill folder."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent


def workspace(value=None):
    return Path(value or os.getenv('COMPONENT_INSPECTION_HOME') or
                (Path.home() / '.component-inspection')).expanduser().resolve()


def initialize(args):
    parser = argparse.ArgumentParser(description='初始化核验配置，不调用模型')
    parser.add_argument('--home')
    parser.add_argument('--model-url')
    parser.add_argument('--model-name')
    parser.add_argument('--baseline')
    ns = parser.parse_args(args)
    directory = workspace(ns.home)
    directory.mkdir(parents=True, exist_ok=True)
    templates = directory / 'templates'
    templates.mkdir(exist_ok=True)
    installed_templates = []
    path = directory / 'config.yml'
    if path.exists():
        print(json.dumps({'status': 'exists', 'config': str(path),
                          'templates_added': installed_templates,
                          'message': '已存在配置，未覆盖；本地模板也不会被覆盖'}, ensure_ascii=False))
        return 0
    prompts = directory / 'prompts'
    if prompts.exists():
        raise ValueError('目标已有prompts但没有config.yml，请检查目标目录，未覆盖已有提示词')
    shutil.copytree(HERE / 'runtime/prompts', prompts)
    text = (HERE / 'config.example.yml').read_text(encoding='utf-8-sig')
    text = text.replace('http://YOUR_MODEL_HOST:8000/v1',
                        json.dumps(ns.model_url or 'http://YOUR_MODEL_HOST:8000/v1', ensure_ascii=False))
    text = text.replace('YOUR_DEPLOYED_VISION_MODEL',
                        json.dumps(ns.model_name or 'YOUR_DEPLOYED_VISION_MODEL', ensure_ascii=False))
    if ns.baseline:
        text = text.replace('baseline_file: null',
                            'baseline_file: ' + json.dumps(str(Path(ns.baseline).expanduser().resolve()), ensure_ascii=False))
    path.write_text(text, encoding='utf-8')
    print(json.dumps({'status': 'initialized', 'config': str(path), 'workspace': str(directory),
                      'templates': installed_templates,
                      'message': '不安装依赖、不调用模型；填写真实配置后执行doctor及run'}, ensure_ascii=False))
    return 0


def main():
    if sys.version_info < (3, 10):
        print('需要Python 3.10或以上；当前为' + sys.version.split()[0], file=sys.stderr)
        return 1
    os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
    os.environ['PYTHONUTF8'] = '1'
    args = sys.argv[1:]
    if not args or args[0] in ('-h', '--help'):
        print('默认会话模式（不配置接口）：python inspect.py native prepare --reference 当前资料 --photos 照片ZIP --out 任务目录 [--baseline 基线]')
        print('初始化：python inspect.py init --home 工作目录 [--model-url 地址 --model-name 名称 --baseline 基线文件]')
        print('核验：python inspect.py run --home 工作目录 --reference 当前资料 --photos 照片ZIP --scope parts --json')
        print('模板：python inspect.py templates --home 工作目录（每次任务均重新读取本地最新版）')
        print('操作：native check、decide、export；复查与批量确认全部在当前对话完成，不生成草稿网页。')
        print('可用--config指定已有配置，或设置COMPONENT_INSPECTION_HOME。')
        return 0
    if args[0] == 'conversation':
        return subprocess.call([sys.executable, str(HERE / 'conversation_delivery.py'), *args[1:]])
    if args[0] == 'native':
        return subprocess.call([sys.executable, str(HERE / 'native_session.py'), *args[1:]])
    if args[0] == 'templates':
        return subprocess.call([sys.executable, str(HERE / 'template_manager.py'), *args[1:]])
    if args[0] == 'finish':
        raise ValueError('R5已取消草稿网页；请在当前对话用自然语言完成复查与导出')
    if args[0] == 'init':
        return initialize(args[1:])
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--home')
    parser.add_argument('--config')
    ns, forwarded = parser.parse_known_args(args)
    config = Path(ns.config).expanduser().resolve() if ns.config else workspace(ns.home) / 'config.yml'
    if not config.is_file():
        raise ValueError('找不到配置：' + str(config) + '；先init初始化或--config指定原CLI配置')
    # argv list preserves spaces and Unicode; never invoke a shell.
    return subprocess.call([sys.executable, str(HERE / 'runtime/inspect_cli.py'),
                            *forwarded, '--config', str(config)])


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
    except Exception as error:
        print('错误：' + str(error), file=sys.stderr)
        raise SystemExit(1)
