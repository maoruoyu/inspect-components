#!/usr/bin/env python3
"""Resolve and inspect live report/PCB templates before every inspection task."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys


HERE = Path(__file__).resolve().parent
SKILL_ROOT = HERE.parent
ASSETS = SKILL_ROOT / "assets"
# The sibling inspect.py entry point must not shadow Python's stdlib inspect.
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != HERE]
import inspect as _stdlib_inspect
sys.path.insert(0, str(HERE))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _metadata(path: Path) -> dict:
    stat = path.stat()
    return {
        "path": str(path),
        "sha256": _sha256(path),
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
    }


def _resolve_config_path(value, config_dir: Path) -> Path | None:
    if value in (None, ""):
        return None
    path = Path(str(value)).expanduser()
    return (config_dir / path).resolve() if not path.is_absolute() else path.resolve()


def _load_template_config(config_path: Path | None) -> dict:
    if not config_path or not config_path.is_file():
        return {}
    raw = config_path.read_text(encoding="utf-8-sig")
    try:
        import yaml
        data = yaml.safe_load(raw) or {}
        templates = data.get("templates") or {}
    except ModuleNotFoundError:
        templates = {}
        in_templates = False
        for line in raw.splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            if not line.startswith((" ", "\t")):
                in_templates = line.strip() == "templates:"
                continue
            if in_templates and ":" in line:
                key, value = line.strip().split(":", 1)
                templates[key.strip()] = value.strip().strip("'\"")
    if not isinstance(templates, dict):
        raise ValueError("config.yml中的templates必须为对象")
    return templates


def resolve_templates(home=None, config=None, report_template=None, pcb_reference=None, include_pcb=True) -> dict:
    workspace = Path(
        home
        or os.getenv("COMPONENT_INSPECTION_HOME")
        or (Path.home() / ".component-inspection")
    ).expanduser().resolve()
    config_path = Path(config).expanduser().resolve() if config else workspace / "config.yml"
    configured = _load_template_config(config_path)
    config_dir = config_path.parent

    def choose(explicit, config_key, local_names, asset_names):
        candidates = []
        if explicit:
            candidates.append(Path(explicit).expanduser().resolve())
        configured_path = _resolve_config_path(configured.get(config_key), config_dir)
        if configured_path:
            candidates.append(configured_path)
        candidates.extend(workspace / "templates" / name for name in local_names)
        candidates.extend(Path.cwd() / "templates" / name for name in local_names)
        candidates.extend(Path.cwd() / name for name in local_names)
        candidates.extend(ASSETS / name for name in asset_names)
        for candidate in candidates:
            if candidate.is_file():
                return candidate.resolve()
        raise ValueError("找不到模板；已检查：" + "；".join(str(p) for p in candidates))

    report = choose(
        report_template,
        "report",
        ["通用检验报告模板.xlsx"],
        ["通用检验报告模板.xlsx"],
    )
    pcb = None
    if include_pcb or pcb_reference:
        pcb = choose(
            pcb_reference,
            "pcb_reference",
            ["PCB版本信息库.xlsx", "PCB版本库.xlsx", "PCB版本.xlsx"],
            ["PCB版本信息库.xlsx", "PCB版本库.xlsx", "PCB版本.xlsx"],
        )
    return {
        "workspace": str(workspace),
        "config": str(config_path) if config_path.is_file() else None,
        "report": report,
        "pcb_reference": pcb,
    }


def _text(value) -> str:
    return str(value or "").strip()


def inspect_report_template(path) -> dict:
    import openpyxl

    source = Path(path).expanduser().resolve()
    workbook = openpyxl.load_workbook(source, read_only=False, data_only=False)
    try:
        selected = None
        layout = None
        for sheet in workbook.worksheets:
            component_header = None
            pcb_title = None
            pcb_header = None
            for row in sheet.iter_rows(min_row=1, max_row=min(sheet.max_row, 250), max_col=min(sheet.max_column, 20)):
                values = [_text(cell.value) for cell in row]
                if component_header is None and {"序号", "元器件名称", "型号", "检验结果"}.issubset(set(values)):
                    component_header = row[0].row
                if pcb_title is None and any("PCB版本" in value for value in values):
                    pcb_title = row[0].row
                if "序号" in values and "PCB板" in values and "版本信息" in values:
                    pcb_header = row[0].row
                    if pcb_title is None:pcb_title=max(component_header or 1,pcb_header-1)
                    break
            if component_header and pcb_title and pcb_header:
                selected = sheet.title
                layout = {
                    "main_sheet": sheet.title,
                    "component_header_row": component_header,
                    "pcb_title_row": pcb_title,
                    "pcb_header_row": pcb_header,
                    "max_row": sheet.max_row,
                    "max_column": sheet.max_column,
                }
                break
        if not selected:
            raise ValueError("通用检验报告模板缺少元器件表头或PCB版本区段")
        result = _metadata(source)
        result.update(layout)
        result["layout"] = dict(layout)
        result["sheet_names"] = list(workbook.sheetnames)
        return result
    finally:
        workbook.close()


def _extract_sample(row_values, sheet_name):
    text = " ".join(_text(value) for value in row_values)
    name = re.search(r"样品名称[：:]\s*(.+?)(?=样品型号|合格|$)", text)
    model = re.search(r"样品型号[：:]\s*(.+?)(?=备注|合格|$)", text)
    return (name.group(1).strip() if name else sheet_name, model.group(1).strip() if model else "")


def inspect_pcb_reference(path) -> dict:
    import openpyxl

    source = Path(path).expanduser().resolve()
    workbook = openpyxl.load_workbook(source, read_only=True, data_only=False)
    entries = []
    try:
        if "PCB版本库" in workbook.sheetnames:
            sheet = workbook["PCB版本库"]
            rows = sheet.iter_rows(values_only=True)
            headers = [_text(value) for value in next(rows)]
            aliases = {
                "product": ("产品/方案", "产品", "方案"),
                "sample_name": ("样品名称",),
                "sample_model": ("样品型号",),
                "no": ("PCB序号", "序号"),
                "pcb_name": ("PCB板", "PCB名称", "板卡名称"),
                "version": ("参考版本", "版本信息", "PCB版本"),
                "source_sheet": ("来源工作表", "来源Sheet"),
            }
            index = {}
            for key, names in aliases.items():
                index[key] = next((headers.index(name) for name in names if name in headers), None)
            required = ("pcb_name", "version")
            if any(index[key] is None for key in required):
                raise ValueError("PCB版本库工作表缺少PCB板或版本信息列")
            for row in rows:
                if not any(value not in (None, "") for value in row):
                    continue
                item = {key: (_text(row[pos]) if pos is not None and pos < len(row) else "") for key, pos in index.items()}
                item["product"] = item.get("product") or sheet.title
                if item["pcb_name"] or item["version"]:
                    entries.append(item)
            source_mode = "normalized_library"
        else:
            for sheet in workbook.worksheets:
                max_row,max_col=sheet.max_row,sheet.max_column
                if max_row is None or max_col is None:
                    from openpyxl.utils.cell import range_boundaries
                    _,_,max_col,max_row=range_boundaries(sheet.calculate_dimension(force=True))
                values = list(sheet.iter_rows(min_row=1, max_row=min(max_row, 250), max_col=min(max_col, 12), values_only=True))
                sample_name, sample_model = _extract_sample(values[1] if len(values) > 1 else [], sheet.title)
                header = None;pcb_col=None;version_col=None;no_col=None
                for row_index, row in enumerate(values):
                    texts = [_text(value) for value in row]
                    if "PCB板" in texts and ("版本信息" in texts or "参考版本" in texts):
                        header = row_index;pcb_col=texts.index("PCB板")
                        version_col=texts.index("版本信息") if "版本信息" in texts else texts.index("参考版本")
                        no_col=texts.index("序号") if "序号" in texts else None
                        break
                if header is None:
                    continue
                for offset,row in enumerate(values[header + 1 :],1):
                    pcb_name = _text(row[pcb_col] if pcb_col is not None and pcb_col < len(row) else "")
                    version = re.sub(r"\s+", "", _text(row[version_col] if version_col is not None and version_col < len(row) else ""))
                    no = _text(row[no_col] if no_col is not None and no_col < len(row) else offset)
                    if pcb_name or version:
                        entries.append({
                            "product": sheet.title,
                            "sample_name": sample_name,
                            "sample_model": sample_model,
                            "no": no,
                            "pcb_name": pcb_name,
                            "version": version,
                            "source_sheet": sheet.title,
                        })
            source_mode = "product_sheet_text_library"
        if not entries:
            raise ValueError("PCB参考文件中未找到可用PCB版本记录")
        result = _metadata(source)
        result.update({
            "source_mode": source_mode,
            "sheet_names": list(workbook.sheetnames),
            "entry_count": len(entries),
            "products": sorted({entry["product"] for entry in entries}),
            "entries": entries,
            "decision_boundary": "仅作板卡识别和历史版本参考；新任务必须读取当前实物丝印，不继承历史合格结论",
        })
        return result
    finally:
        workbook.close()


def inspect_templates(home=None, config=None, report_template=None, pcb_reference=None, include_pcb=True) -> dict:
    resolved = resolve_templates(home, config, report_template, pcb_reference,include_pcb)
    result = {
        "workspace": resolved["workspace"],
        "config": resolved["config"],
        "report": inspect_report_template(resolved["report"]),
    }
    result["pcb_reference"]=(inspect_pcb_reference(resolved["pcb_reference"]) if resolved["pcb_reference"]
                             else {"loaded":False,"reason":"已显式关闭PCB文字版本库读取"})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home")
    parser.add_argument("--config")
    parser.add_argument("--report-template")
    parser.add_argument("--pcb-reference")
    parser.add_argument("--no-pcb", action="store_true", help="明确跳过PCB文字版本库")
    parser.add_argument("--output")
    args = parser.parse_args()
    result = inspect_templates(args.home, args.config, args.report_template, args.pcb_reference,not args.no_pcb)
    if args.output:
        destination = Path(args.output).expanduser().resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
