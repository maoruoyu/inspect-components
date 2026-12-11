# inspect-components · 元器件核验

一个面向 PCB / 元器件来料核验的 Agent Skill：沿用当前会话本地大模型的视觉能力，自动比对基线与当前主要元器件资料的文字和图片，再核验实物元器件、PCB 及可选位置图，自动分图、纠正顺序、复查问题，并生成差异报告与主要元器件清单检验报告。

默认**不需要**另填模型地址、模型名或密钥，也不需要部署第二个视觉模型。脚本只负责提取、完整性检查、证据存档与报告导出，不调用隐藏的外部模型。

## 主要能力

- **基线比较**：文字字段与图片双图比对，变化事实不删除，仅记录差异。
- **实物核验**：照片顺序只接受三种可证明来源（资源管理器视图索引、显式顺序清单、ZIP/文档条目顺序），冻结顺序后逐图「单图单 ID」首读并立即写回证据。
- **证据链**：每张图记录 `image_id`、`input_index` 与 `SHA256`，型号判定必须能在同一 `image_id` 的冻结首读中逐字定位。
- **PCB 与位置图**：默认 parts 核验元器件与 PCB，可按用户选择扩展位置图对比；PCB 板号与版本从本地版本库补充，每块板独立成行。
- **动态模板**：每次任务重新读取用户本地最新正式报告模板与 PCB 版本库的单元格结构，用户改本地文件后下一个任务自动生效，无需重装 Skill。
- **原格式导出**：实际调用随包导出入口生成 `xlsx`，主表序号严格递增、图片与首读证据一致，导出前回读自检。
- **对话优先**：复查、批量确认与例外说明都在当前对话完成，不生成草稿网页、不启动本机服务。

## 目录结构

```
inspect-components/
├── SKILL.md                    # Skill 主说明与执行规则
├── README.md
├── agents/openai.yaml          # 宿主接口元数据（显示名、图标、隐式调用策略）
├── assets/
│   ├── icon.svg
│   ├── 通用检验报告模板.xlsx      # 正式报告版式来源
│   └── PCB版本信息库.xlsx        # PCB 板号与版本信息库
├── references/                 # 详细规则文档
│   ├── native-session.md       # 默认的当前会话执行流程
│   ├── workflow.md             # 判定与修复规则
│   ├── template-management.md  # 动态模板管理
│   ├── conversation-delivery.md# 对话交付与导出
│   ├── runtime-resilience.md   # 防卡死与限次修复
│   ├── configuration.md        # 独立 CLI 配置
│   └── commands.md             # 独立 CLI 命令
└── scripts/
    ├── inspect.py              # 入口，按子命令分发
    ├── native_session.py       # 当前会话模式：prepare / check / summary / deliver
    ├── report_delivery.py      # 报告导出与自检
    ├── conversation_delivery.py
    ├── template_manager.py
    ├── template_layout.py
    ├── photo_order.py          # 照片顺序捕获与快照
    ├── guarded_run.py          # 带超时的受控执行
    ├── config.example.yml
    └── runtime/                # 独立 CLI 运行时
        ├── inspect_cli.py      # run / resume / review / decide / finalize ...
        ├── inspection_engine.py
        ├── cli_base.py
        ├── requirements.txt
        └── prompts/            # 视觉提示词
```

## 环境要求

- Python **3.10+**
- 依赖见 [`scripts/runtime/requirements.txt`](scripts/runtime/requirements.txt)：

```
httpx[socks]>=0.27,<1
Pillow>=10,<13
PyMuPDF>=1.24,<2
openpyxl>=3.1,<4
PyYAML>=6,<7
pywin32>=306; sys_platform == "win32"
```

## 快速开始

默认会话模式（推荐，无需配置接口）：

```powershell
python scripts/inspect.py native prepare --reference <当前主要元器件资料> --photos <实物照片ZIP> --out <结果目录>/<运行时间>/_task [--baseline <基线资料>]
python scripts/inspect.py native check --job <任务目录>
python scripts/inspect.py native summary --job <任务目录>
python scripts/inspect.py native deliver --job <任务目录>
```

仅在用户明确要求独立 CLI 模式或续跑已有 CLI 任务时，才需要初始化配置：

```powershell
python scripts/inspect.py init --home <工作目录> --model-url <地址> --model-name <名称>
python scripts/inspect.py doctor --home <工作目录>
python scripts/inspect.py run --home <工作目录> --reference <当前资料> --photos <照片ZIP> --scope parts --json
```

退出码约定：`0` 未发现未决项，`2` 已出结果但仍待复核，`1` 错误，`130` 中断。

## 在无文件访问能力的宿主里使用（LMArena 等）

LMArena 这类评测界面没有文件系统、不能执行代码，也就无法「打开文件夹」。做法是把 skill 文件夹打包成它能接收的上下文：

```powershell
python lmarena/build_bundle.py --root . --out lmarena/dist --mode lite --pages
```

产物：`bundle-core/lite/full.txt`（3.6k / 12.8k / 86.6k token 三档）、按文件边界切好的 6 个粘贴片段、17 页逐页 PNG、文件清单与哈希 manifest。步骤、校验方法与任务模板见 [lmarena/README.md](lmarena/README.md)。

代价是确定性部分失效：照片顺序快照、SHA256 证据与 xlsx 导出只能在本地执行，LMArena 侧只能产出文字结论与 CSV。

## 关键约束（详见 SKILL.md）

- 照片顺序不可靠（非视图索引、非显式清单、非压缩包条目顺序）时**停止**，不生成报告。
- 不根据邻近器件、板上功能或外观推断型号；位号/丝印不清即记「未读清」。
- 性能、产地、真伪、认证有效性不靠照片自动认证。
- 只有真实用户给出的判断才进入人工列，助手自复查不计为人工确认。

## 说明

`assets/` 中的模板与版本库仅为版式与文字来源，任何历史照片都不会进入识别、复查或新报告；导出前会删除版式来源中的全部图片。
