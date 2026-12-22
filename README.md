# 统计审评 AI PoC

基于医院需求材料整理的本地概念验证原型。保留原有智航工作台作为唯一使用入口，将 SDTM→ADaM 流程与受控 Agent 辅助能力整合到同一页面。常规材料解析在本机进行；大模型默认关闭，只有使用者明确启用并按任务逐份选择获准的规则文本或 SAS 源码后才会调用。原型不连接医院系统、不接收临床数据记录、不执行 SAS。

## 目标实施方案与可编辑 PPT（V3.2）

沿用原七章结构，补齐问题与术语、原始需求冲突、各分析模块输入/工具/输出/人工确认、Agent 编排、规则证据模型、跨天恢复、模块内 Skill 契约、受治理反馈更新、TEAE 全流程例子、验证指标、人力排期与本地运行说明。Skill 在原模块中维护，不另建业务平台。V3.2 保留原始 DOCX 的四项交付，并单独记录 Excel 对首期 ADaM/SDTM 起点和敏感性程序范围的冲突，建议分阶段推进且待负责人确认边界。方案区分目标设计与当前 PoC 状态。

- [完整方案 Word（V3.2）](docs/统计审评PoC方案.docx)、[离线预览](docs/统计审评PoC方案.html)、[PDF](docs/统计审评PoC方案.pdf)、[Markdown 正文](docs/solution.md)。PDF 已按本版 HTML 重新导出。
- [一体化流程适配版 Word（V3.2）](docs/统计审评PoC方案_一体化流程适配版.docx)、[Markdown 正文](docs/统计审评PoC方案_一体化流程适配版.md)：图 3-1 单独横向排版，并按 A1–A7、B1–B7 展开责任和放行条件。配套 PPT 尚未更新至 V3.2，正式汇报前需复核阶段边界。
- [21 页可编辑 PPT](docs/统计审评PoC完整方案与流程图.pptx)、[演示文稿同源 PDF 预览](docs/统计审评PoC演示文稿预览.pdf)、[全部幻灯片缩略图](docs/ppt预览/全部幻灯片缩略图.png)。该 PPT 在本轮 V3.2 范围修订前生成，可能保留旧的首期边界；作为主要汇报交付前需按 V3.2 复核更新。PPT 第 4、5、11、13 页为流程图，所有图形、文字和连接线均为可编辑对象；预览由相同绘图数据生成，不是 PowerPoint 自动导出。
- [业务流程与 Skill 持续改进融合版单页 PPT](docs/统计审评Agent业务与方法改进一体化流程图.pptx) 将单研究审评和原模块方法更新绘在同一张图上；另有 [PNG 预览](docs/统计审评Agent业务与方法改进一体化流程图.png) 与 [SVG 源图](docs/统计审评Agent业务与方法改进一体化流程图.svg)。图形、文字和连接线都是可编辑 PowerPoint 对象。
- [主流程 PNG](docs/统计审评PoC流程总览.png)、[SVG](docs/统计审评PoC流程总览.svg)；[详细 Mermaid 图](docs/医院业务Agent流程图.svg)、[源文件](docs/医院业务Agent流程图.mmd)。另有 [Agent 工具链](docs/业务Agent工具链.svg)、[任务恢复](docs/业务任务状态恢复.svg)、[模块方法持续改进](docs/模块方法持续改进.svg)。
- [项目流程讲解与详细使用指南 Word](docs/项目流程讲解与详细使用指南_20261214.docx)、[Markdown](docs/项目流程讲解与详细使用指南_20261214.md)、[打包下载 ZIP](docs/项目流程讲解与详细使用指南_20261214.zip)。配套 [5 页可编辑流程汇报 PPT](docs/统计审评项目流程汇报_20261214.pptx)、[流程图 PNG](docs/统计审评项目流程图_20261214.png)、[SVG](docs/统计审评项目流程图_20261214.svg) 和 [Mermaid 源文件](docs/统计审评项目流程图_20261214.mmd)。早期导出文件保留当时的界面。当前敏感性操作请看[通用方法图解](examples/general_sensitivity/通用敏感性分析-操作图解.pdf)和[原研究三方案](docs/本轮研究口径合成ORR演示操作指南.md)。
- 原 V2.1 与 V2.2 保存在 `docs/history/`，同目录旧文件名已同步到 V3.0。

原始 DOCX 明确要求四项交付，Excel 对首期是否包含 SDTM→ADaM 衍生和敏感性程序有冲突。V3.2 目标方案保留两份来源，建议采用 ADaM 起点首期 PoC、SDTM 衍生和敏感性程序后续扩展，并要求立项负责人书面确认边界。2026-12-08 完成了 20261127 真实材料静态解析，并通过平台后端对真实 SAP/SAS 文件完成三类模型任务、四次调用；另在 Chrome 工作台用真实 SAP 实际触发一次模型调用。模型候选仍待人工审核，统计结论和 SAS 执行验证仍需独立确认。逐项状态见[需求实现与验收矩阵](docs/需求实现与验收矩阵.md)、[真实材料技术报告 PDF](docs/真实材料AI接入技术报告_20261208.pdf)、[Word](docs/真实材料AI接入技术报告_20261208.docx)、[使用指南 PDF](docs/真实材料系统流程与使用指南_20261208.pdf)、[Word](docs/真实材料系统流程与使用指南_20261208.docx)及[真实材料 AI 审阅流程图](docs/真实材料AI审阅流程_20261208.svg)。

## SDTM→ADaM 工作台界面

- [智航工作台实验版](web/zhihang-workbench.html)：作为本地服务唯一首页打开，沿用原始 `智航工作台.html` 的导航、视觉样式和交互结构；规则审阅页内已加入可选 Agent 工具链和模型材料选择。
- 原独立 PoC 页面源码保留在 `web/index.html` 供开发参考。服务访问 `/index.html` 或 `/enhanced.html` 时会返回智航首页，避免使用者进入第二套界面。
- [原工作台风格流程适配展示页](docs/智航工作台_SDTM_ADaM流程适配版.html)：保留原工作台风格，展示四阶段说明和四项交付关系。
- 原始 `原始文档/智航工作台.html` 保持不变，集成页面副本在 `web/zhihang-workbench.html`。

当前可用工作台在 `http://127.0.0.1:8766/`，健康检查为 `http://127.0.0.1:8766/api/health`。若需重启，在已激活的 `.venv` 中运行 `python -m poc.server`。`.txt` 格式 SAS 程序需放入“申请人 SAS 源码”栏。逐步操作见[真实材料使用指南](docs/真实材料系统流程与使用指南_20261208.pdf)及[在线版](docs/真实材料系统流程与使用指南_20261208.html)。真实 AI 调用清单可在“规则审阅”中的“后端模型服务与调用记录”查看，也可下载 [JSON 记录](web/experiment-results/真实材料AI调用记录_20261208.json)。实验报告和静态 CSV 结果见[实验报告 PDF](web/experiment-results/20261127统计审评实验报告.pdf)、[HTML](web/experiment-results/20261127统计审评实验报告.html)及 `web/experiment-results/`。

导出脚本仅生成文档，不改变业务运行逻辑。Python 依赖见 `scripts/document-export-requirements.txt`，Node 脚本需要 Puppeteer。先生成 PPT 与同源 SVG，再导出文档：

```bash
python -m pip install -r scripts/document-export-requirements.txt
python scripts/build_review_presentation.py
python scripts/build_review_documents.py
node scripts/render_review_documents.cjs <puppeteer模块目录>
python scripts/build_review_documents.py
node scripts/render_review_presentation.cjs <puppeteer模块目录>
```

第二次生成 Word 用于嵌入最新 PNG；Mermaid 详细图可用 `mmdc -i docs/医院业务Agent流程图.mmd -o docs/医院业务Agent流程图.svg -c scripts/flowchart-theme.json -b white` 重绘。PPT 第 4 页与文档主流程图使用完全相同的绘图数据；正文 `solution.md` 的 Mermaid 块会同步为 `.mmd`。如果修改正文的业务步骤，需同步修改 `build_review_presentation.py` 的演示内容再重新生成。

## 快速开始

需要 Python 3.9 或更高版本。进入本目录后：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m poc.server
```

浏览器打开 `http://127.0.0.1:8766`。常规资料入口用于 XML、SAS、DOCX、PDF 或纯文本定义/规则/源码；普通临床 CSV 不作为资料文件解析。服务只在内存中处理本次上传，不会把文件写入项目目录。真实研究资料尚未获准接入前，请只使用 `examples/synthetic/` 或 `examples/synthetic_orR_workflow/` 中的合成材料。

运行测试：

```bash
python -m unittest discover -s tests -v
```

## 试跑闭环

1. 在智航工作台的“资料与规则”入口选择 `examples/synthetic/` 内的 `define_adam.xml`、`sap_excerpt.txt` 和 `applicant_baseline.sas`。示例 SAS 故意包含年龄硬赋值与受试者去重，用于观察风险提示，不能作为正确的复核程序。`adam_baseline.csv` 是后续 SAS 演示用合成数据，不是 TFL 结果表。
2. 完成材料解析后，进入“规则审阅”页的“可选 Agent 辅助审阅”区域，选择复核任务并运行工具链。它会抽取规则证据、读取 ADaM define.xml、提出字段映射、扫描申请人 SAS 风险并检查阻断条件。页面显示工具轨迹、待补条件和交给审阅员的问题。
3. 如需大模型补充规则候选，在 Agent 区明确启用模型辅助并逐份勾选获准发送的 SAP / 规则材料。Agent 的结果仍需人工核对，不会自动批准规则、生成 SAS 或执行程序。
4. 在“代码工作台”选任务、补全 ADaM 数据集和变量映射，确认规则与分析范围后生成受限 SAS 候选程序。
5. 在医院批准的受控 SAS 环境中执行候选程序，保存 SAS Log 和复核结果 CSV。原型本身不会执行 SAS。
6. 上传 SAS Log 与复核/申请人结果 CSV，查看日志错误提示和按主键对齐的结果差异，再由统计专家核查。

示例变量映射和假数据见 `examples/synthetic/`。可先在 SAS 中编辑并运行 `load_synthetic.sas` 导入演示 ADSL，再通过界面上传对应 define.xml，确认 `analysis_population` 和 `baseline` 两条候选规则，生成基线程序。将生成代码中的 `/CHANGE/TO/APPROVED/ADAM/PATH` 改为同一演示目录后，在 SAS 中执行。生成代码需要映射复核，不能作为生产代码直接运行。

## SDTM→ADaM 四阶段工作流

侧边栏“SDTM→ADaM 流程”按新流程图组织为：

1. **资料解析**：登记并区分 SDTM/ADaM define.xml，抽取数据集、变量和 define.xml 明示的来源关系，展示等宽关系图；缺少来源说明的目标变量单独标为待核。
2. **规则与程序核验**：读取经审评筛选的规则摘录，拆解申请人 SAS 源码中的步骤、代码行、常量赋值提示和外部依赖；逐条展示规则原文与可能相关代码，所有规则仍需审评员确认。
3. **复核程序编制**：将已确认规则与审评员确认的源/目标变量映射写入 SAS 候选程序，并记录静态检查结果。当前生成器只生成元数据和映射足以支持的衍生代码；主要统计方法未由实际 SAP 明确时，会在程序中保留 TODO 并标为“部分生成”，不猜测分析方法。
4. **敏感性程序**在“中心验证 → 敏感性分析”选择本轮登记的主要结果 SAS 或“程序复核”已生成的适用快照。默认按本研究 SAP 编制一到多份独立候选。需要时可逐段编写单个方案。只有材料符合既有研究配置时，才提供 ORR/BOR 三方案。

可以用以下无临床记录的合成材料体验：`define_sdtm.xml`、`define_adam_from_sdtm.xml`、`sdtm_adam_rules_excerpt.txt`、`applicant_sdtm_adam.sas`。上传时把 XML 标记为各自 define.xml，把规则文件标记为“经审评筛选的规则摘录”，把 SAS 文件标记为“申请人 SAS 源码”。确认不含临床数据后解析。四条 SDTM→ADaM 映射由合成 define.xml 的显式来源生成；需在阶段二逐条确认规则，在阶段三逐条选规则并确认映射后才可生成。

### 跨研究敏感性程序编制

进入“中心验证 → 敏感性分析”，选择“通用 · 按 SAP 调整主程序”。上传的主分析 SAS、ADaM 定义和已核对的 SAP 原文共同决定本轮方案。可验证的筛选条件和同表字段替换可由本地匹配提出建议。未明确的部分可人工补充，获准后也可以按方案请求模型协助。核对具体代码后，每批可选 1 至 20 项，下载 SAS、代码差异和规则依据。工作台不运行 SAS。

[实机操作图解](examples/general_sensitivity/通用敏感性分析-操作图解.pdf) · [练习材料和验收步骤](examples/general_sensitivity/README.md) · [开发与使用指南](docs/通用敏感性程序候选生成-开发与操作指南.md)

### 原研究的 ORR/BOR 三方案

在[智航工作台](http://127.0.0.1:8766/)打开“资料与来源”。②选择 ADaM define.xml，③选择 SAP PDF，⑤选择 [SAMPLE_PRIMARY_ORR_CHESON_FAS.sas](examples/standard_upload_sensitivity_demo/SAMPLE_PRIMARY_ORR_CHESON_FAS.sas)。④只登记申请人的衍生源码。⑥ TFL 可留空。解析后到“规则审阅”核对主分析及三个具体方案，再到“中心验证 → 敏感性分析”核对主程序，选择“ORR/BOR 三方案”。

检查三项引文和六个字段，按材料逐项确认后点击“生成三方案 SAS 候选”。在“三方案生成结果”中分别展开源码和 SAP 依据，逐份点击“下载该方案 SAS”。SAMPLE 仅用于流程测试，方案 1 的靶病灶缩小输出待补。工作台未运行 SAS，没有计算研究结果。

[现场清单](../20261127/敏感性分析-操作清单.md) · [完整操作指南](../20261127/敏感性分析测试指南.md) · [三方案实现说明](docs/真实研究三方案敏感性生成器_实现与使用说明.md)

该工作流是静态概念验证，不会自动批准规则，不会推断未明示的变量来源，不会运行统计程序或判断统计结果正确。阶段三的衍生候选不等于可直接交付或执行的完整复核程序。

## Agent 与自进化边界

本 PoC 的 Agent 是一个**受约束的工具编排 Agent**：运行计划固定且可检查，按资料类型调用本地解析/扫描工具，再依据结果判断是否缺材料、缺证据或缺唯一字段映射。可选大模型只帮助提出附加规则候选，模型引文必须能在上传原文中找到。Agent 不批准规则、不生成或执行 SAS、不决定统计学口径，也不写入知识库。模型运行状态与统计结论正确性是两回事。

当前版本**没有自进化功能**：不会根据审阅员点击或反馈自动训练模型、改规则、改提示词或更新模板。后续若要持续改进，应先留存经治理允许的匿名化审阅反馈，经统计专家归纳、SAS 回归测试和版本审批后，再显式发布规则或程序模板更新；每次修改需能回滚并有版本记录。

### Skill 沉淀

医院业务 Agent 的 Skill 建议作为现有分析模块中的检查清单、工具约束、模板说明和回归案例维护。是否沉淀取决于方法能否复用和验证，不取决于对话轮数或持续时长；长任务恢复需要另存任务状态、材料版本、确认记录和执行结果。当前固定代码尚未接入版本化方法包，目标流程见 `docs/solution.md`。项目中 `.agents/skills/statistical-review-agent/SKILL.md` 是开发辅助说明，与这里的医院业务方法资产无关。

## 可选模型 API

离线模式默认启用。若医院批准将指定的 SAP / 规则文本发给 OpenAI-compatible 服务，在项目根目录创建 `.env`（已被 Git 忽略）：

```dotenv
LLM_BASE_URL=https://api.openai.com/v1
LLM_MODEL=<你有权限使用的模型名>
OPENAI_API_KEY=<你的密钥>
```

也可以复制项目中的 `.env.example` 为 `.env` 后填写。

密钥只由本机 Python 服务读取，通过服务端 HTTP `Authorization: Bearer` 请求发送；不要把密钥放进 HTML、浏览器 JavaScript、聊天记录或版本控制。国产模型网关可把 `LLM_BASE_URL`、`LLM_MODEL` 和 `LLM_API_KEY` 改为服务商提供的兼容地址、模型名与密钥。智航 Agent 面板提供规则候选提取、SAS 程序解释、规则与程序对照三种可选任务，按任务逐份选择获准材料。不要发送患者级数据、TFL 或日志。2026-12-08 本机 `.env` 仅将 `LLM_MODEL` 改为 `deepseek-ai/DeepSeek-V4-Flash`，API base 与 API key 保持原值。Chrome 使用合成 SDTM/ADaM define、SAP 与 SAS 完成页面 UAT，声明无临床数据后解析，显示 4 条明确来源、0 条待核、7 条规则、4 个程序步骤、1 条风险提示。随后三种任务均真实调用成功，HTTP 200，规则提取4/4、SAS解释4/4、规则—程序对照5/5引文匹配。request ID 与 manifest 见下文。候选仍待人工审核。

真实材料 Chrome 浏览器自动化端到端验证：20 份真实材料上传并解析，结果为 926 条来源关系、407 项待核、649 条规则候选、708 个 SAS 步骤；规则审阅页用真实 SAP 实际调用模型成功，HTTP 200，12 条候选、6/12 引文匹配，invocation `rule_extraction_20261208_184340_f06acff2`，provider request `01a255408455c001944b4b713f07086f`。候选尚未人工审核，不能视为统计结论已确认。

Chrome 页面三项真实调用及结果展示已完成合成材料 UAT。规则候选提取：4 条候选，4/4 引文匹配，HTTP 200，request ID `01a25360b09d5b7104571a971bb3bc2b`，manifest `rule_extraction_20261208_095934_16f7b1ea.json`。SAS 程序解释：4 条候选，4/4 引文匹配，HTTP 200，request ID `01a25360e89979bba01279d69e003588`，manifest `sas_explanation_20261208_095949_28096a96.json`。规则与程序对照：5 条候选，5/5 引文匹配，HTTP 200，request ID `01a2536118a3167b66a506c3981b7fd5`，manifest `rule_comparison_20261208_100004_fbfcb329.json`。三个清单均位于 `knowledge_db/manifests/` 并纳入最终 ZIP。候选仍待专家审核。DeepSeek-V4-Pro 的 401/503 和超时是历史记录。37 项自动化测试通过；测试通过不等于统计业务验收或模型准确率验证。该 UAT 不证明真实研究材料质量或统计业务结论正确。

## 项目文件

- `docs/solution.md`：问题定义、范围、设计理由、流程图、风险控制、工时及验收建议。
- `docs/医院业务Agent统计审评方案.md`：`docs/solution.md` 的同步副本，用于导出原方案 Word、PDF 和离线 HTML。
- `docs/医院业务Agent流程图.mmd`：可单独复用的 Mermaid 流程图源文件。
- `poc/`：HTTP 服务、受约束 Agent、资料解析、SDTM→ADaM 静态核验、SAS 模板、日志与结果比对。
- `web/`：本地工作台界面及四阶段 SDTM→ADaM 流程页面。
- `examples/synthetic/`：无临床记录的合成 define.xml、规则文字、SAS 源码及既有 ADaM 演示材料。
- `tests/`：核心逻辑测试。

SDTM→ADaM 静态审阅还会提示 SAS 连续比较表达式（例如 `low <= value <= high`），以便核对代码是否按变量区间判断。该提示属于静态风险线索，不代替 SAS 执行和统计专家裁定。保存为 TXT 的 SAS 源码也可在材料用途中明确标记为申请人程序。

生成的 SAS 程序会将字符型 FASFL（TEAE 任务通常应改为适用的安全集标志，例如 SAFFL）按指定值过滤。基线任务检查每位受试者只有一行；连续、二分类和 KM 任务要求源数据先依 SAP 筛选到单一参数/访视，程序再次检查受试者重复并中止。

工作台统一使用 `8766` 端口。服务仅绑定 `127.0.0.1`。启动时如果该端口已有本项目服务在运行，直接使用现有服务，不要再启动第二份。
