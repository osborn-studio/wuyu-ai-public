import { config } from './config.ts';
import { one, run, transaction } from './db.ts';
import { saveTemplate, saveExam, grade, uid } from './domain.ts';
import type { Paper, Question } from '../shared/types.ts';
const q = (n: number, type: 'single' | 'multiple', stem: string, texts: string[], correctAnswers: string[], explanation: string): Question => ({ id: `q${n}`, type, stem, options: texts.map((text, i) => ({ id: String.fromCharCode(65 + i), text })), correctAnswers, explanation, points: 10, source: '演示资料 · 企业协作与信息安全手册（示例内容，非 gbrain 检索结果）' });
const questions: Question[] = [
  q(1, 'single', '收到要求提供企业账号验证码的陌生消息时，最合适的做法是？', ['立即提供验证码，避免影响工作', '先核实对方身份，并拒绝共享验证码', '把验证码发到工作群请同事判断', '将验证码截图保存后转发'], ['B'], '验证码属于身份验证信息，不应向任何人透露，应通过可信渠道核实请求。'),
  q(2, 'single', '在跨部门项目开始前，首先应明确哪项内容？', ['会议纪要的字体', '项目目标、责任人与交付标准', '所有成员的个人偏好', '项目结束后的庆祝方式'], ['B'], '明确目标、职责和交付标准，可以降低沟通成本和后续返工风险。'),
  q(3, 'multiple', '以下哪些做法有助于保护企业知识资产？', ['按需授予文档访问权限', '使用公共网盘公开共享内部资料', '定期复核外部协作者的访问权限', '离职交接时回收账号与设备权限'], ['A', 'C', 'D'], '最小权限、定期复核和及时回收权限，有助于降低企业资料泄漏的风险。'),
  q(4, 'single', '发现项目存在延期风险时，应该优先如何处理？', ['等到截止日再说明', '尽早同步风险、影响范围与备选方案', '自行修改所有人的交付日期', '删除原来的排期记录'], ['B'], '及时暴露风险并给出影响分析与备选方案，有助于团队提前协调资源。'),
  q(5, 'multiple', '一份便于执行的会议纪要通常包含哪些内容？', ['关键决策与背景', '行动项与负责人', '行动项截止时间', '与会议无关的个人信息'], ['A', 'B', 'C'], '会议纪要应让团队清晰了解决策和行动计划，避免包含无关个人信息。'),
  q(6, 'single', '处理包含客户个人信息的文档时，应优先遵循哪项原则？', ['信息越完整，分享范围越广越好', '仅收集和共享完成任务所必需的信息', '为方便查阅，将链接设为任何人可访问', '把原始客户数据发到公开讨论区'], ['B'], '数据最小化原则要求仅处理业务所需信息，并控制共享范围。'),
  q(7, 'single', '当你发现知识库文档中的流程已经过时时，合适的处理方式是？', ['继续照旧执行，不反馈', '向文档负责人反馈，确认后更新并记录变更', '未经核实直接删除整份文档', '只在私聊中告诉一位同事'], ['B'], '知识库变更需要经过核实并保留记录，确保读者可追溯变更依据。'),
  q(8, 'multiple', '以下哪些是有效的项目复盘内容？', ['对照目标分析结果', '识别可复用的有效做法', '只追究个人责任，不分析流程', '形成改进措施并指定负责人'], ['A', 'B', 'D'], '复盘关注目标、事实、原因和改进，并将有效经验沉淀为可复用知识。'),
  q(9, 'single', '企业账号密码应如何设置？', ['所有系统使用同一个短密码', '使用复杂且独立的密码，并启用多因素验证', '使用姓名加生日', '把密码贴在显示器旁方便查看'], ['B'], '独立复杂密码与多因素验证能降低凭证泄漏造成的风险。'),
  q(10, 'multiple', '发布一份团队流程文档前，应该检查哪些内容？', ['流程适用范围与前置条件', '各步骤的责任人和输出', '版本号与更新时间', '是否加入与流程无关的内部机密'], ['A', 'B', 'C'], '适用范围、职责、输出和版本信息能够帮助使用者正确理解与执行流程。'),
];
export function seedDemo() {
  if (!config.demo || one("SELECT value FROM metadata WHERE key='demo_seeded'")) return;
  transaction(() => {
    for (const d of [['demo-root', '知序科技', null], ['demo-product', '产品设计部', 'demo-root'], ['demo-tech', '研发中心', 'demo-root'], ['demo-ops', '运营中心', 'demo-root'], ['demo-hr', '人力资源部', 'demo-root']]) run('INSERT OR IGNORE INTO departments(id,name,parent_id) VALUES(?,?,?)', ...d);
    const names = Array.from({ length: 12 }, (_, i) => i === 0 ? '演示管理员' : '学员' + String(i).padStart(2, '0'));
    names.forEach((name, i) => run('INSERT OR IGNORE INTO users(id,name,department_ids,role) VALUES(?,?,?,?)', i === 0 ? 'demo-admin' : `demo-user-${i}`, name, JSON.stringify([['demo-hr', 'demo-product', 'demo-tech', 'demo-ops'][i % 4]]), i === 0 ? 'admin' : 'employee'));
  });
  const paper: Paper = { title: '企业协作与信息安全基础', description: '让安全意识融入日常协作。适用于新员工入职及全员年度知识回顾。', questions };
  const t1 = saveTemplate(paper, 'demo-admin', 'seed');
  const t2 = saveTemplate({ title: '新员工入职 · 协作规范', description: '从目标对齐到知识沉淀，建立团队协作的共同语言。', questions: questions.filter(q => ['q2', 'q4', 'q5', 'q7', 'q8'].includes(q.id)).map(q => ({ ...q, points: 20 })) }, 'demo-admin', 'seed');
  saveTemplate({ title: '数据保护与账号安全', description: '掌握信息分级、权限管理与个人数据保护的基本原则。', questions: questions.filter(q => ['q1', 'q3', 'q6', 'q9'].includes(q.id)).map(q => ({ ...q, points: 25 })) }, 'demo-admin', 'seed');
  const users = Array.from({ length: 11 }, (_, i) => `demo-user-${i + 1}`), time = Date.now();
  const exam = saveExam({ title: '全员信息安全 · 月度知识测评', templateId: t1.id, durationMinutes: 45, passScore: 60, startsAt: new Date(time - 86400000).toISOString(), endsAt: new Date(time + 7 * 86400000).toISOString(), reviewPolicy: 'after_close', userIds: users, departmentIds: [] }, 'demo-admin');
  run("UPDATE exams SET status='published' WHERE id=?", exam.id);
  for (let i = 2; i <= 8; i++) {
    const answers = Object.fromEntries(questions.map((q, j) => [q.id, j < i + 2 ? q.correctAnswers : []]));
    const result = grade(questions, answers), start = new Date(time - (9 - i) * 3600000).toISOString(), end = new Date(Date.parse(start) + 22 * 60000).toISOString();
    run('INSERT INTO attempts(id,exam_id,user_id,answers_json,started_at,deadline_at,submitted_at,score,correct_count,graded_json) VALUES(?,?,?,?,?,?,?,?,?,?)', uid(), exam.id, `demo-user-${i}`, JSON.stringify(answers), start, new Date(Date.parse(start) + 45 * 60000).toISOString(), end, result.score, result.correctCount, JSON.stringify(result.grades));
  }
  saveExam({ title: '新伙伴入职 · 第一课', templateId: t2.id, durationMinutes: 30, passScore: 60, startsAt: new Date(time + 86400000).toISOString(), endsAt: new Date(time + 8 * 86400000).toISOString(), reviewPolicy: 'immediate', userIds: ['demo-user-1', 'demo-user-9', 'demo-user-10', 'demo-user-11'], departmentIds: [] }, 'demo-admin');
  run('INSERT INTO metadata(key,value) VALUES(?,?)', 'demo_seeded', new Date().toISOString());
}
