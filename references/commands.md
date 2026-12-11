# 独立CLI中文意图与命令

默认用native-session.md中的当前会话模式；下文只兼容已有CLI任务，不把这些手动步骤交给用户。

在<python> <skill>/scripts/inspect.py后追加下列参数。使用实际绝对路径解释器和入口，每条命令带--config <config.yml>或--home <workspace>。路径作为独立参数传递，不拼shell字符串。

| 请求 | 参数 |
|---|---|
| 按固定基线核验两文件 | run --reference <current> --photos <actual> --scope parts --json |
| 明确三份资料 | run --baseline <baseline> --reference <current> --photos <actual> --scope parts --json |
| 位置图也比较 | scope换成all |
| 只做位置图实物 | scope换成position，仍先比较基线资料 |
| 中断继续 | resume --job <job.json> --json |
| 重试执行错误 | resume --job <job.json> --retry-failed --json |
| 复查项目/照片 | review --job <job.json> --item <R003或P003> --json |
| 复查基线双图/位置图 | review --job <job.json> --item <B001或L001> --json |
| 汇总证据问题 | native check --job <任务目录>；一次返回全部常见问题并带停止状态 |
| 旧版离线证据页 | preview --job <job.json> --json，取review_page |
| 导入人工判定 | apply --job <job.json> --decisions <decisions.json> --json |
| 人工判符合/不符合 | decide --job <job.json> --item R003 --action <pass或fail> --note <依据> --json |
| 接受基线变化 | decide --job <job.json> --item T001 --action accept_change --note <依据> --json |
| 等补资料 | decide --job <job.json> --item R005 --action pending --note <缺什么> --json |
| 交换照片 | map --job <job.json> --row R003 --photo P004 --swap --note <依据> --json |
| 解释，不改结论 | ask --job <job.json> --question <问题> --json |
| 导出草稿 | export --job <job.json> --output <dir> --json |
| 按已审核判定正式导出 | finalize --job <job.json> --output <dir> --json |
| 明确要求带问题正式导出 | finalize --job <job.json> --allow-unresolved --output <dir> --json |

R清单项目，P实物照片，T基线文字，B基线图像，L位置图，U未对应照片。基线原始图片也有B编号，但--item取审核页条目编号。未配对的单侧基线图不能review强比。

confirm确认自动结论，原本不确定时不消除未解决。pass/fail须用户已有明确实际判定。exclude只排除未对应无关照片，不隐藏检验项目。accept_change仅用于基线，变化事实不删。所有人工动作需真实备注。

R5取消finish和review.html。人工判定、批量确认与Sheet选择通过当前对话完成；结果改变后旧revision可能失效，不修改revision强过校验。

默认两份报告都生成。--sheets all全部；main省略位置图和基线差异Sheet；main,position附位置图；main,baseline附基线。实物差异与未对应照片始终保留，不因筛选隐藏问题。Sheet筛选不改变测试范围。

读取stdout JSON，stderr是进度。0完成且无未解决；2已出结果但待复核；1错误；130中止。不得因退出码2丢弃结果。报错时保留终端已打印job路径，用于续跑。

最终检验报告使用用户本地动态模板，填写姓名为当前清单名截至“主要元器件清单”+检验报告-姓名-当天日期.xlsx。--inspector可在用户已给出姓名时使用，不自行猜测姓名。
