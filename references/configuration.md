# 独立CLI兼容配置（非默认）

当前对话模型模式不读取本文件、不需要另填接口，直接按native-session.md执行。仅独立CLI/旧任务继续使用以下配置。

## 选择工具与初始化

在支持SKILL.md、且有文件和终端执行能力的智能体中加载本Skill。Skill把中文请求转换为工具操作；裸DeepSeek聊天接口不能凭此文件自动运行Python或生成Excel。程序调用用户配置的视觉接口，与承载Skill的助手所用模型是两回事。

选择Python 3.10以上解释器。先检查实际版本；原电脑曾有3.6.5与3.9.25环境，不能将历史版本当当前事实，也不要覆盖科研环境。已有合适环境则复用，否则在独立workspace创建环境。以下<skill>和<workspace>都替换为实际绝对路径。

```powershell
& '<新版Python完整路径>' --version
& '<新版Python完整路径>' -m venv '<workspace>/.venv'
& '<workspace>/.venv/Scripts/python.exe' -m pip install -r '<skill>/scripts/runtime/requirements.txt'
& '<workspace>/.venv/Scripts/python.exe' '<skill>/scripts/inspect.py' init --home '<workspace>'
```

Linux解释器为<workspace>/.venv/bin/python。安装依赖需可用包源；离线现场用相同系统/架构/Python版本准备的wheelhouse。不自带模型或Python。init只生成配置、提示词和模板目录，不请求模型，也不附带或覆盖Excel模板。config.yml、prompts、templates、jobs和reports在workspace，均与Skill本身分离。

已有CLI2配置直接给所有命令加--config <已有config.yml>，不需init，也不搬旧任务。init缺省位置为~/.component-inspection；可指定--home或设置COMPONENT_INSPECTION_HOME。

## 接口与基线

先读已有配置或宿主受支持连接器已提供的真实配置，不重复向用户提问。配置不可用时默认返回当前会话模型直接识图模式；仅用户坚持独立CLI且确实缺接口信息才说明阻塞，不猜测地址。生成的config.yml含：

```yaml
version: 1
model:
  base_url: http://YOUR_MODEL_HOST:8000/v1
  name: YOUR_DEPLOYED_VISION_MODEL
  api_key_env: DEEPSEEK_API_KEY
  context_tokens: 1000000
  output_tokens: 8192
  timeout: 300
  max_images: 0
  max_payload_mb: 64
  image_token_estimate: 32768
runtime:
  data_dir: ./jobs
  output_dir: ./reports
  max_upload_mb: 200
  max_unpack_mb: 1000
  max_archive_entries: 5000
  prompts_dir: ./prompts
templates:
  report: ./templates/通用检验报告模板.xlsx
  pcb_reference: ./templates/PCB版本信息库.xlsx
workflow:
  baseline_file: null
```

base_url到接口基础前缀，程序自行追加/chat/completions。模型名用实际部署名。相对runtime、templates和baseline_file均相对于config.yml目录。用户可直接修改或替换templates中的两个文件，下次任务自动读取。Windows基线路径建议D:/核验资料/基线.pdf。设置后每批只要当前资料与照片。

如需密钥，终端设置$env:DEEPSEEK_API_KEY='真实密钥'（PowerShell）或export DEEPSEEK_API_KEY='真实密钥'（bash）。不写入Skill、不打印、不进报告；新终端可能需重新设置。

```text
<python> <skill>/scripts/inspect.py doctor --home <workspace> --json
<python> <skill>/scripts/inspect.py doctor --home <workspace> --check-model --json
```

第一条离线，第二条做真实文本请求，不证明视觉能力。用已人工核对的小批真实资料run，核对audit原始回复确认图片效果。必须在能访问服务器的执行环境运行，转换格式不能代替网络连接。

## 输入形式

- 三份：run --baseline <baseline> --reference <current> --photos <actual>。
- 固定基线后两份：run --reference <current> --photos <actual>。
- 两个包：run --bundle <documents.zip> --photos <actual.zip>。资料包根目录manifest.json为{"baseline":"基线.pdf","current":"当前.pdf"}，两份资料支持PDF/DOCX/XLSX/UTF-8 TXT，不按文件排序猜角色。

实物优先原图ZIP；元器件、PCB和位置图由图像内容分类；初始按原输入顺序对应，不按器件名重排，不要求照片有器件名，位置图目录可名“位置图”。DOCX引线组合和XLSX绘图图表不完整渲染时提示提供PDF。ZIP不递归，不支持加密包、RAR或7z。

模型、配置、提示词或代码变化后不绕过任务指纹；新建对照任务，或用户明确要求局部review并保留历史。
