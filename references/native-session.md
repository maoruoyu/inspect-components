# 当前会话模型执行

## 默认路径

当前模型用宿主看图工具直接识读；不需要config.yml、不运行API doctor、也不再次配置视觉模型。native_session.py不做识别。它只处理文件及报告；不得把执行该脚本当作完成大模型测试。

自动选可用Python 3.10+，已有依赖则复用；否则独立虚拟环境装scripts/runtime/requirements.txt。prepare仅提取文件，不发网络请求、不降原图分辨率；PDF按2倍栅格化保留整页，XLSX/DOCX提取能力警告保留。需要版面/引线组合时再用宿主文档渲染工具看完整页面，不能声称提取位图等于所有图形全部核对。

```text
<python> <skill>/scripts/inspect.py native prepare --baseline <baseline> --reference <current> --photos <photos> --scope parts --out <task>
```

在当前清单旁建立`<当前清单文件名>_核验结果/<YYYYMMDD-HHMMSS>/`，prepare的`--out`使用该运行目录下`_task`。新对话、重新识读或重新生成必须新建运行目录；只有用户明确继续同一运行且输入指纹一致时才读取旧任务。photos为文件夹时必须成功捕获资源管理器当前视图，或通过`--order`提供显式顺序；成功后保存`photo_order.snapshot.json`。视图捕获失败时停止，不按名称、时间或目录枚举继续。ZIP/文档输入使用其条目顺序并记录来源。

目录读取默认静默在后台完成。成功时不要在对话顶部输出目录树、完整路径列表、逐图日志、联系表或缩略图，也不要在正式报告顶部增加“照片文件夹读取”区块。对话只报告总张数和完成状态；异常时才说明顺序来源或缺失文件。

当前模型逐图首读，不给照片内容补字，每个图片文件首轮只读一次。一次首读生成一个image_id记录，但片式电阻与片式电容可以在两个finding中引用同一个image_id，不能把“首读记录不重复”误解成“照片绝不复用”。role仅用于排除可选位置图，绝不能用来把元器件局部照和PCB整板照重新分组。提取完整inventory和image_reads后执行`native plan`：先按序号固定inventory；PCB照片块取完整输入序列末尾、长度等于PCB清单项数；前段为元器件块。总数不等于两块总数，且不是已验证的片式电阻/电容共图少一张时，plan必须停止。photo_sequence.json和initial_pairs一旦生成即冻结。普通元器件或PCB只有在同一image_id首读中明确读出的身份与当前行不符时才改配，记录correction_reason；改配只换photo_id，不重排inventory、no或报告行。无明确身份的照片保持原位。片式电阻/电容共图须有同图覆盖依据，并由用户确认或后续清晰锚点验证；照片少一张仅是线索，不是单独依据。

## 结构化证据

将以下结构写到<task>/evidence.json，保持manifest_fingerprint和scope。不是让用户写，全部由助手完成。

- execution.mode固定active_conversation_model；execution.model为宿主实际公开的名称或“当前会话模型（具体名称未公开）”。不写虚构接口/模型名称，不把宿主模型分析称人工。
- evidence.json必须从本run的evidence.template.json新建，manifest_fingerprint必须等于本run manifest；禁止复制上一run的image_reads、findings、initial_pairs或human。报告概览写入run_id和输入指纹。
- stages恰好六个：baseline_text、baseline_images、mapping、actual_parts、automatic_review、position。每个为{status,reason}；status为complete/partial/not_run/not_selected。只有parts下position、position下actual_parts可not_selected。未完成须说明具体缺什么。
- inventory保留全部原表行，每行{id,no,kind,name,source,fields,model,approved_markings,unused,unused_basis}。kind为component/pcb，source含原文页码/Sheet/行号，fields保留所有原字段，不只保留型号。空白不擅补，unused只有明确未使用依据才true。
- prepare预先生成每张图的image_reads骨架`{image_id,image_sha256,input_index,role:"unknown",observed:""}`。后台必须一次只查看一个image_id，核对路径与SHA256，随后只更新该骨架的role和observed再进入下一张；禁止无标签多图批量识读。role=component/pcb/position/document/unknown；observed是真实首读内容或具体不可读原因。SHA不一致、observed为空或ID重复均禁止导出。
- findings包括基线、每个所选清单行、PCB、所选位置图、未对应照片。每个{id,category,item_id,title,status,expected,observed,reason,evidence,review}。category为actual/pcb/baseline_text/baseline_image/position/unmatched。status为pass/different/uncertain/missing/error/recorded/unused/not_run。actual/pcb须item_id对应inventory；普通元器件与PCB主图不重复，片式电阻/片式电容可按已验证共图关系引用同一主图。额外PCB建立source明确“实物发现记录”的pcb行，单独计数。
- 每个actual/pcb finding必须显式写`primary_image_id`和`identity_check:{result,basis}`。自动pass还必须由该主图的evidence.quote逐字包含清单型号或approved_markings；quote必须存在于同一image_id的冻结image_reads.observed中，并填写region。照片属于某行的解释不能代替可见丝印，不得借用另一张图的识读文字。连续未识别照片的状态必须uncertain且保持原顺序。同一主图原则上一行；仅片式电阻和片式电容按已验证复用关系共用，并在两行写相同`shared_photo_basis`。
- evidence为[{image_id,quote,region}]，quote实际所见，region用文字位置即可。双图差异必须引用双方；baseline_image引用B与A，position引用A与P。baseline_text依据baseline_diff.txt和原文字段页码。
- review为{performed:true,method,observation,evidence,source_image_id,attempts:1}；它表示基于冻结首读的照片改配，不表示重新看图。只有首读文字唯一对应目标行且photo_id实际改变时才允许performed:true。模糊、反光、遮挡、缺标签、只读片段和证据不足必须performed:false并直接uncertain；同一照片不得出现第二条image_reads或attempts>1。
- human由native decide保存，仅用户明确给出实际判定时使用，不自行写“人工确认”。
- sample可包含从当前资料实际提取的sample_name、model、supplier。PCB finding的actual_version必须逐字来自本次primary_image_id对应evidence.quote；遮挡、模糊或不完整时不得写完整版本或recorded，不得使用PCB文字库、历史报告内容或版式来源图片补全。
- warnings保留所有未覆盖字段、阶段或文档抽取限制。不能用电气参数无法照片验证不断要求补材料，型号/认可丝印满足即可完成该项标识核验。

最小单行例（只是结构样例，不是真实检验数据）：
```json
{"id":"R001","category":"actual","item_id":"R001","title":"光耦","status":"pass","expected":"型号LTV816；清单认可丝印816D","observed":"816 D","primary_image_id":"P015","identity_check":{"result":"match","basis":"器件本体可读丝印816 D，与清单认可丝印唯一对应"},"reason":"同一清单行已明确认可816D，实物读数匹配；仅确认标识，不认证真伪或CTR","evidence":[{"image_id":"P015","quote":"816 D","region":"器件本体中间"}],"review":{"performed":false}}
```

先生成草稿：
```text
<python> <skill>/scripts/inspect.py native export --job <task>
```
先执行`native check --job <task>`一次列出全部常见证据问题，再整批修复。脚本校验指纹、覆盖行、阶段状态、双侧图像证据、问题复查记录、人工依据并自动计数，生成套用用户通用模板的draft检验报告、差异报告、audit和summary。引用原图，不降低原图质量；移动任务须保留_assets及整个目录。

R5不生成审核网页。无未决项时直接`native export --final`；有争议或用户要求逐项查看时，在当前对话展示对应证据并用`decide`保存用户判断。

姓名规则：截取当前资料文件名至“主要元器件清单”，追加“检验报告-姓名-YYYYMMDD.xlsx”；跳过姓名时省略姓名，日期按当天北京时间。正式报告默认写入当前主要元器件清单所在目录，可用`--output`改目录。正式主表“型号”列只写清单型号，不写规格、品牌、容量或识读解释；这些信息保存到本次核验记录、差异报告和audit。禁止用新建普通明细表替代动态读取的通用模板。

## 复查与自然语言人工判定

“复查R005”：重看相应图片、重新对照并更新evidence.json的原自动结论与review，保留旧记录history。若自动证据改变，清除过期human至history，由用户重新给出实际判定。再次export。不要用decide代替模型复查。

“R005判符合，因为补充照片上看到了ER14250”：用户已作判断时执行：
```text
<python> <skill>/scripts/inspect.py native decide --job <task> --item R005 --status pass --note <实际依据> --user-instruction <用户原话>
```

decide保存原结论、用户原话、时间和证据指纹，自动更新草稿。用户已明确要求按判定出报告时，所有未决解决后export --final；否则在对话中集中说明未决项。用户确认不符合用different；不是必须全合格才能正式出报告。未完成基线/位置图等阶段不能靠把个别行判符合消除。

## 报告检查

由最终明细分别计数元器件、PCB与位置图。不能把同一差异多条建议当多个不合格清单行。概览和明细必须一致；自动复查与真实人工判断分开。报告保留基线全字段、双方实际所见、所选位置图成对结果、缺资料阶段。数据长可在证据页续写，不能缩小字号或截断证据。


## 对话二次处理与跳过

用户明确选择不二次审核时使用`export --final --current-verdict`；可以带未决或未执行项导出最终文件，但保留待复核、不合格和未执行原状态，并标注未二次审核。不得为导出而伪造人工通过。

位置图必须在prepare时scope all或position。自然语言“包含元器件位置图对比”映射all，“仅做元器件位置图对比”映射position；普通核验默认parts，不能暗中声称位置图已比。


后续流程以conversation-delivery.md为准：草稿仅供内部留证，默认自动复查完成后直接对话导出，不再使用finish或逐项网页确认。
