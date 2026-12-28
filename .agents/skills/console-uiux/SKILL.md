---
name: console-uiux
description: 用于 QwenPaw Console 的页面盘点、交互设计、可见改动和体验验收，核对布局、集合操作范围、组件复用及失败恢复。纯后端、网站与无界面影响的任务无需加载。
---

# Console 体验工作方法

按[仓库指令](../../../AGENTS.md)确认授权与范围。先看真实入口、调用方和测试，区分[设计依据](../../../design.md)与现有行为。按实际影响选择下表路径，涉及共享行为时覆盖其消费者。

## 核实复用范围

按[任务](../../../.github/console/components.md#task-examples)查找已有组件，在目标版本核对[实际调用方](../../../.github/console/components.md#verified-controls)和业务职责。样式与提示就地修正，任务受阻时说明替代路径、能力去向和恢复方式。组合变化按[控件决策](references/control-selection.md)说明差异，新流程先对齐主任务、失败和退出。

## 改动尺度与可执行检查

| 任务 | 最小流程 |
| --- | --- |
| 局部修复 | 复现问题，定位同因入口，先验证改前失败，再原样复跑。文案核对实际显示及辅助名称。按受影响路径记录结果和缺证，无需填完整模板。 |
| 单页调整 | 按[区域清单](templates/surface-map.md)标出主区、次级入口与关键状态的改动、沿用或暂缓范围。逐区对照邻页和改前实景，验到最深受影响状态。 |
| 新公共组件或跨页变更 | 先列调用方与状态归属，核对[共享默认行为](../../../.github/console/components.md#editor-and-control-defaults)。新共享行为至少用两个真实消费者对照，写清共用边界、业务例外、失败路径及回退方法。 |

每项行为选一个最能检出错误的主要测试层，优先扩展已有用例，用反例和相邻合法例验证。其他层只补独有风险，如浏览器焦点或服务端持久化。保留已有有效断言和规定检查。

涉及取消、并发、写入、权限或恢复时，即使只改一处也必须验证关键失败路径。按[异步两阶段](references/state-and-recovery.md#异步两阶段)区分发送前取消与已发送后取消，核对目标、请求次数、迟到回执和恢复结果。

开发前后按同一基准执行[适用检查](../../../.github/console/checks.md)，按[检查分级](../../../.github/console/checks.md#decision-gates)记录命令、退出结果及盲区。先修共享依赖错误，复核提示按原因归组。只改规范时做脚本自测与引用核验，勿因提示数量扩大改动。

## 按任务取用

- **盘点与设计**　全站先列入口再抽样，按[盘点模板](templates/inventory-record.md)记录版本、路由、宿主和证据。参照[变更前问题](../../../design.md#before-implementation)明确主任务、保留能力和可删项。需要对标时用[对标模板](templates/benchmark-analysis.md)比较同一任务。
- **验证与复评**　按[测试有效性与交接](references/verification-effectiveness.md)区分历史问题与新回归，复用已有报告。类型错误见[类型检查处置](references/verification-effectiveness.md#类型检查处置)。
- **视觉与导航**　按[角色契约](../../../design.md#control-state-colors)做[状态色回放](references/rendered-validation.md#状态色回放)。主题、长译文和响应式见[渲染验收](references/rendered-validation.md)，折叠导航、固定入口和窄屏长文本见[移动导航与标识符](references/rendered-validation.md#移动导航与标识符)。
- **编辑与配置**　焦点、弹层、自动保存和请求时序见[状态与恢复](references/state-and-recovery.md)。配置读写或调度按[配置分层补验](references/config-integration.md)选适用项。配置页和诊断工作台核对[宿主末项](references/rendered-validation.md#宿主与末项)与[反馈和目标](references/state-and-recovery.md#反馈与目标)，回放主任务、最后一个可操作项和失败恢复。

## 基准与还原

核对提交、工作区差异、候选、设计版本、裁决和入口。跨工作树确认接收方可读同版依据。缺失时用已核验快照或规范与现有测试，列出缺证。

深度治理按 [L1–L5](../../../design.md#inspect-the-complete-task) 在[验收记录](templates/acceptance-record.md)分列功能回放、视觉品质、组件依据和产品落地条件。进入二级视图的展开和失败状态，验标题、操作命中、末项、退出、重试和焦点。按[复跑示例](../../../.github/console/checks.md#on-demand-regression)补验，首页矩阵不能证明子状态。

按稿交付并排核对定稿及后续裁决、改前实景和候选实景。保持宿主、数据、视口一致，逐项检查新增、沿用、应消失内容和条件分支。说明差异理由及验收责任人，缺任一方不认定完全还原，未决取舍集中交回。

## 定位与复用

源码路径相对 console/src。核对权限和状态归属后再决定能否共享。

| 关注点 | 优先检查 |
|---|---|
| 主壳与嵌套 | layouts、pages/SettingsCenter、components/PageShell 和 PageHeader。检查标准与 compat 组合的标题语义 |
| 样式和帮助 | styles/tokens.css、styles/layout.css、components/InlineHelp。Tools 自有 Popover 的首次触摸另验 |
| 工具 | pages/Agent/Tools 的入口与 useTools。区分过滤结果、可操作全集和写入后的真实状态 |
| 技能 | pages/Agent/Skills、pages/Settings/SkillPool 与已共享的 SkillsToolbar。区分页面选择与服务端变更 |
| 会话 | pages/Control/Sessions 下的 SessionRow、SelectionBar、useRowPress 与 SessionConfirmation。核对本页和已加载范围、逐层退出、筛选外对象及失败重试。详情对照定时任务，改名对照侧栏 SessionItem |
| MCP | pages/Agent/MCP 的能力判断、筛选与数据加载。管理区异常时核对供方是否仍可用 |
| 运行配置 | pages/Agent/Config、RuntimeWorkbench、useAgentConfig、hooks/useAutoSave。核对字段作用域、自动保存、切换对象和失败恢复 |
| 模型配置 | pages/Settings/Models、GlobalModelDefaults、useProviders、供应商与模型管理弹窗。核对默认引用、接入版本、凭据和模型能力归属 |

复用时复核默认提示、外层留白和数值语义。导入数、样式计数和脚本通过都不能证明视觉一致。删除前检查动态导入、注册表、SDK、测试和插件依赖。主题复用现有链路，不建立页面私有调色板。

## 跨页对照（控件或操作变化时）

按 [控件选择与反馈](../../../design.md#control-choice-and-feedback) 对照同一任务的实际调用方，并排检查找到对象、操作、生效与恢复的路径。说明保留差异的用户理由。数字字段先查单位、合法步长和特殊值，筛选与编辑分别验键盘。移除状态或入口前，演示异常仍可发现、外部变化可获取、草稿可退出。

## 跨页布局核对

涉及页面外壳、页头、工具栏或集合布局时，按[布局约束](../../../design.md#page-layout-and-shared-controls)、[组件归属](../../../.github/console/components.md#layout-integration)和[七页用例](../../../.github/console/visual-review.md#cross-page-checks)选一个邻页。在同一宿主、侧栏状态和缩放下切页，记录可用宽度、首行标题位置、内容边线、操作区及折行点。按[同页双入口](references/rendered-validation.md#同页双入口)分别核验直达与设置中心的分隔线、展开控件及失败恢复。先定位外层留白和标题归属，再决定改动层级。更新场景检查详情、单项确认、筛选外目标和失败重试，不让悬停成为唯一信息入口。

## 集合设计校正

按[集合契约](../../../design.md#console-collection-management)、[卡片与列表规范](../../../design.md#collection-cards-and-rows)和[公开视觉用例](../../../.github/console/visual-review.md)做[同类页面对照](references/pattern-reuse.md#同类页面对照)。明确首屏对象、下一动作、异常及移入详情的内容。按实际支持的视图验收，不补未授权形态。双视图用同一组正常和异常项分别操作，记录宽度、焦点与未测分支。交付者和独立验收者分列，仅在明确安排独立对照实验时隔离同题答案。

含开关的集合先区分单项、工作区和只读来源。按[作用域与尾部操作](../../../design.md#switch-placement-and-collection-scope)和[命中验证](references/rendered-validation.md#尾部操作与空态)检查最终渲染，不能只量外层留白。

## 管理列表与轻量交互

按 [Design System v1.5](../../../design.md#management-list-decisions) 在当前页面核对最短常用路径。对照[控件决策](references/control-selection.md)记录字段去向、容器理由和已有同类操作。从发现入口验到长列表末项、取消、失败恢复与键盘逐层退出。

## 批量操作复核

核对总数、状态分类、匹配集和确认范围。全量命令可由菜单发起，少量已选动作直接展示，分发保留目标与冲突审阅。对直接选择，按[操作回放](../../../.github/console/visual-review.md#direct-selection)记录进入、勾选、筛选、确认、恢复和退出所需的点击或按键。

按 [批量操作菜单与确认](../../../design.md#batch-action-menus-and-confirmation) 走查选择动作、审阅影响、取消和提交。分别检查无筛选、部分隐藏和零匹配。展开名单核对实际目标与分组，再折叠确认关键信息仍可见。将视觉检查与实际请求、回读及失败恢复分开记录。

## 证据纪律

先核对测试数据目录，按仓库要求隔离读写并脱敏。分别记录操作、观察值与恢复结果。配置变更区分组件、浏览器、持久化和运行时生效，注明模拟边界。未跑的检查不得报通过，写明缺口与最小复验步骤。材料留在获准位置，不将历史编号或临时结论写入 Skill。

按[证据分工与交接](references/verification-effectiveness.md#证据分工与交接)明确责任人，在同一任务中设计并执行验证。注明同版证据来源，换版说明差异、复用依据与补验范围。异步协作聚合唤醒，首轮集中反馈结果和缺口。

## 面向社区的交付

1. 按 [治理入口](../../../.github/console/README.md) 区分补证、既定方案实现、独立设计和共享契约变更。复用已有盘点，只补入口和行为差异。
2. 使用 [贡献与评审表](../../../.github/console/contributing.md) 作为共同交付格式。A 线列原能力去向和可执行的成功、退出、失败路径。B 线按 [组件目录](../../../.github/console/components.md) 核对消费者、权限、草稿、持久化和恢复归属。填写实际验证和未验证项。
3. 交接前补齐可复现样本、入口和视口，逐项注明权限来源和失败语义。未知项写清待确认人及阻塞的决定。可参考 [模型配置练习](../../../.github/console/model-exercise.md)。
4. 验证社区可用性时，新会话只给任务和公开仓库入口，不传内部设计结论。原设计独立保留。按任务结果、能力完整性、复用边界、异常恢复和证据逐项比对。区分规范缺口、执行遗漏和合理设计差异，仅将跨页成立的规则写回公共文档。

## 搜索与结果恢复

- 按[搜索契约](../../../design.md#collection-search-and-recovery)复验[控件与请求](references/rendered-validation.md#集合搜索与恢复反例)。区分输入、提交、回执与最终结果。离页再返回、分批加载或逐项写入按[返回与提交](references/state-and-recovery.md#返回与提交)抽查。
- 报表、任务和权限按[结果契约](../../../design.md#report-graphics-and-uncertain-results)执行[画布、回执与撤权复验](references/rendered-validation.md#画布回执与撤权复验)。跨页命令、路由和刷新另验[跨文档反例](references/rendered-validation.md#路由宿主与跨文档反例)。重定向到其他页面不算第二入口。

## 变体与交付门槛

按[控件规格](../../../.github/console/components.md#control-variants)核对两个真实消费者的提示、重复字段、低频动作及禁用状态。按实际可用宽度验证断点前后、表格横滚和弹层末项。查询、读写、日期和共享选择控件用[时序反例](references/rendered-validation.md#编辑纠错与字段时序)。分别报告适用的类型、设计和布局检查结果、既有失败、人工复核项及缺证。
