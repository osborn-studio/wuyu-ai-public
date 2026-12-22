# 物语 · 应用源码

物语把餐饮门店的采购对账、顾客点评分析和薪酬报表处理放在一个工作台里。考试工作台单独提供学习、出题、考试和成绩管理功能。

本仓库提供独立的脱敏源码快照，适合阅读实现和使用自行构造的样例做开发。仓库中没有生产数据、账户目录、业务表格、运行凭据或部署环境。

## 从哪里开始读

| 模块 | 源码入口 | 主要职责 |
| --- | --- | --- |
| 工作台 | [后端入口](chat-main/app/main.py) · [页面](chat-main/public) | 请求路由、工作台与移动端交互 |
| 采购 | [采购模块](chat-main/app/procurement) | 解析、核对采购记录，处理回执与提醒 |
| 点评 | [点评模块](chat-main/app/reviews) | 解析点评、汇总分析结果、生成报表 |
| 薪酬 | [报表模块](chat-main/app/payroll) | 合并表格、核对字段、拆分结果 |
| 考试 | [前端](gbrain-exam-workspace-main/src) · [服务端](gbrain-exam-workspace-main/server) | 管理题库、考试和权限 |

## 本地开发边界

- Python 项目要求 Python 3.10 或以上。依赖见 [requirements.txt](chat-main/requirements.txt)。考试工作台使用 TypeScript，Node.js 版本要求见 [package.json](gbrain-exam-workspace-main/package.json)。
- 门店、供应商和区域名称已经通用化。采购模块的[三个配置样例](chat-main/app/procurement/config)只包含空结构。需要时复制到同一目录，去掉文件名中的 `.example`，填入自行构造的测试值。实际配置文件已列入忽略清单。
- 对接钉钉时，需要自行配置企业标识、接收人和应用凭据。工作台页面从名为 `dingtalk-corp-id` 的 HTML meta 标签读取企业标识。应用密钥只在服务端配置。
- 本版本未提供报表工作簿、媒体文件、模型资源和内部运行脚本。依赖这些资源的模块需要补充适配的本地文件后再验证。请使用独立的测试环境，避免连接真实业务群或发送待办。

## 第三方组件

[DOMPurify](chat-main/public/vendor/dompurify)、[Lucide](chat-main/public/vendor/lucide) 和 [Marked](chat-main/public/vendor/marked) 的许可文件随对应组件保留。各组件适用各自的许可条款。
