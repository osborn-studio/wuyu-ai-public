# 物语 · 应用源码

物语是面向餐饮门店的运营工作台，集中处理采购对账、点评分析和薪酬报表，并提供智能问答。考试工作台是另一个独立应用，用于出题、考试和成绩管理。

本仓库是脱敏源码快照，不含生产数据、业务表格、运行凭据和部署环境。

## 功能

| 模块 | 能做什么 | 源码 |
| --- | --- | --- |
| 采购对账 | 核对送货与应付明细，生成差异表，创建钉钉待办并同步回执 | [procurement](chat-main/app/procurement) |
| 点评分析 | 生成星级报表，在后台做语义分析 | [reviews](chat-main/app/reviews) |
| 薪酬报表 | 合并花名册与考勤，核验总表，按部门拆分 | [payroll](chat-main/app/payroll) |
| 智能问答 | 转发到 Hermes 模型接口，流式返回回答 | [main.py](chat-main/app/main.py) |
| 考试工作台 | 管理题库、考试、成绩和权限，支持 AI 出题 | [gbrain-exam-workspace-main](gbrain-exam-workspace-main) |

## 技术栈

- 物语工作台：Python 3.10+、FastAPI、pandas、openpyxl、静态页面
- 考试工作台：Node.js 22.18+、TypeScript、React、Express、SQLite

## 本地启动

### 物语工作台

    cd chat-main
    python -m venv .venv
    source .venv/bin/activate    # Windows：.venv\Scripts\activate
    pip install -r requirements.txt
    python local_wuyu.py

默认地址：http://127.0.0.1:18651 。可用 `--port` 改端口，用 `--data-dir` 指定数据目录。

首次启动会生成薪酬访问码，保存在数据目录的 `config/payroll-access-code.txt`。

### 考试工作台

    cd gbrain-exam-workspace-main
    npm ci
    npm run dev

构建用 `npm run build`，启动服务端用 `npm start`。

## 配置

凭据只放在服务端环境变量或本地配置中，不要提交到仓库。

| 用途 | 配置项 |
| --- | --- |
| 智能问答 | `HERMES_API_URL`、`HERMES_API_KEY`、`HERMES_MODEL` |
| 薪酬模型 | `PAYROLL_MODEL_BASE_URL`、`PAYROLL_MODEL_API_KEY`、`PAYROLL_MODEL` |
| 表格处理 | `PAYROLL_SOFFICE`，填 LibreOffice 的 soffice 路径；本地启动器默认使用 Windows 路径 |
| 采购推送 | `DINGTALK_PUSH_ENABLED`，默认关闭，只演练不发送 |
| 考试钉钉登录 | `DINGTALK_CORP_ID` 及钉钉应用凭据 |
| AI 出题 | `CODEX_BIN`、`CODEX_HOME`、`GBRAIN_MCP_SERVER` |

采购模块的门店配置样例在 [config](chat-main/app/procurement/config)。复制后去掉文件名中的 `.example`，再填入自行构造的测试值。

## 已知限制

- 仓库未提供星级报表模板、分析资源和工资母版，相关功能需要自行补齐文件。
- 仓库未包含 `tests/` 和 `scripts/`，`npm test`、`npm run check:integrations` 暂时无法使用。
- 点评队列、薪酬任务和问答限流按单进程设计，不要直接开启多个工作进程。
- 请在独立测试环境运行，不要连接真实业务群或发送真实待办。

## 第三方组件

[DOMPurify](chat-main/public/vendor/dompurify)、[Lucide](chat-main/public/vendor/lucide) 和 [Marked](chat-main/public/vendor/marked) 适用各自的许可条款，许可文件随组件保留。
