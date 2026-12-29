# QwenPaw 仓库补充指令

## Console 设计与开发

涉及 Console 页面、外壳、共享控件或插件可见体验时，盘点、设计、实现和评审使用仓库 [console-uiux](.agents/skills/console-uiux/SKILL.md)。纯后端、无界面影响的重构和网站内容不自动触发。

- **依据**　产品决策以 [design.md](design.md) 为准，验收见 [Implementation quality gates](design.md#implementation-quality-gates)。跨工作树用提交或内容摘要核对代码、设计版本、入口和验收依据。缺少 Skill 时用已核验快照，或按设计规范与现有测试验收。依据冲突只暂停受影响部分。
- **范围**　先说明任务、边界、复用对象、受影响入口与验证方法。修复前横查同一根因涉及的状态和调用方，说明修复层级，只改必要部分。未经明确要求不改变其他页面、接口、权限、默认值或操作范围。精简入口要交代能力去向，保留未授权移除的已有能力，无法兼顾时请求裁决。
- **选型**　复用已有盘点，按 [Design System v1.5](design.md#console-design-system-v15) 核对当前入口与实际调用方。按任务、频率与生效时机选择[控件](design.md#control-choice-and-feedback)和最轻可用容器。已授权的同类适配不重复出稿，缺少可复用实现或流程变化时先对齐受影响区域。
- **复用**　对照[组件实表](.github/console/components.md#verified-controls)、[任务示例](.github/console/components.md#task-examples)和真实调用方，区分共享组件、借用交互与业务自管。优先复用组件和语义变量，保留权限、空值与提交语义。新增全局覆盖、硬编码断点或独立组件须说明现有机制的不足、受影响的消费者和撤回方法。
- **页面**　页头、工具栏和集合按[布局边界](design.md#page-layout-and-shared-controls)与[集合规范](design.md#console-collection-management)实施。[卡片与列表](design.md#collection-cards-and-rows)按实际支持的视图同数据验收，按[列表与选择](design.md#management-list-decisions)核对常驻信息、收纳去向和动作范围。
- **行为**　取消、写入、并发、权限、状态归属和恢复改动须验证关键失败路径，保留能检出错误实现的反例。批量写入按[目标与回执](design.md#skills-selection-across-filters)区分可重试、待确认和未尝试项，核对实际请求序列。
- **隔离**　已有服务只读。写入测试、故障注入和 E2E 种子数据使用拦截请求或独立临时环境，禁止指向真实用户数据。证据不得包含凭据、内部路径或私有内容。
- **检查**　Console 源码变更按[增量检查](.github/console/checks.md)指定变更前的 `DS_BASE`，在仓库根运行 `node .github/console/verify.mjs`，再到 console 运行 `npm run check:types`。控件变化复核[相邻消费者](.github/console/components.md#control-variants)，布局变化补 `npm run check:layout`。样式依赖、图标来源和子页见[按需检查](.github/console/checks.md#on-demand-regression)。禁止用换基准、排除文件、减弱测试、隐藏控件或裁切文字掩盖问题。
- **验收**　按[检查分级](.github/console/checks.md#decision-gates)记录范围、失败、复核和缺证。按稿交付须对照定稿及后续裁决。视觉改动附同条件前后对照及[跨页对照](design.md#compare-collection-surfaces)，交互改动说明触发、反馈与恢复。区分静态检查、原型、实景和未验证项，注明组件目录是否需同步。规范落库不代表功能已实现，也不授予实施、提交、推送、发布或外发权限。

## Console 社区协作

- 从[治理入口](.github/console/README.md)选贡献路径。既有行为修复以复现为准，新增交互先确认流程、能力去向与失败恢复。设计确认和实施授权分别记录。
- 按目标分支核实[组件目录](.github/console/components.md)、实际文件、消费者和测试。新共享行为至少比较两个真实消费者，注明反例与回退。不得把本机未跟踪依赖当作公共接口。贡献不依赖个人 Skills、内部任务或非公开资料。
- 按[贡献与评审表](.github/console/contributing.md)记录 A 线用户结果、B 线状态归属与相邻回归。缺证项写明负责人和补验动作。
