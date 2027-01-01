// 在 Node 里用与前端 lintBpmnDiagram 相同的规则模拟体检两套模板。
// 用一个极简 DOM 解析器：这里只提取 id/type/name/sourceRef/targetRef/conditionExpression/default。
const fs = require('fs');
const path = require('path');

const ROOT = path.dirname(__dirname);

function extract(kind) {
  const file = path.join(ROOT, 'tools', 'generated', kind === 'tiered' ? 'flow-tiered.bpmn20.xml' : 'flow-risk.bpmn20.xml');
  return fs.readFileSync(file, 'utf8');
}

function tagOf(xml, tagName) {
  const out = [];
  const re = new RegExp('<' + tagName + '\\b([^>]*?)(?:/>|>([\\s\\S]*?)</' + tagName + '>)', 'g');
  let m;
  while ((m = re.exec(xml)) !== null) {
    const attrs = m[1];
    const body = m[2] || '';
    const get = (n) => { const a = new RegExp(n + '="([^"]*)"').exec(attrs); return a ? a[1] : null; };
    const condM = /<conditionExpression[^>]*>([\s\S]*?)<\/conditionExpression>/.exec(body);
    out.push({ attrs, body, id: get('id'), name: get('name'), source: get('sourceRef'), target: get('targetRef'), default: get('default'), cond: condM ? condM[1].trim() : null });
  }
  return out;
}

function condValues(cond) {
  if (!cond) return [];
  const body = cond.replace(/^\s*\$\{|\}\s*$/g, '');
  const vals = [], re = /['"]([^'"]+)['"]/g; let m;
  while ((m = re.exec(body)) !== null) vals.push(m[1]);
  return vals;
}

function lint(xml, label) {
  const errors = [], warnings = [];
  const err = (m) => errors.push(m), warn = (m) => warnings.push(m);
  const nodes = {};
  ['startEvent','endEvent','serviceTask','userTask','task','scriptTask','exclusiveGateway','inclusiveGateway','parallelGateway','eventBasedGateway'].forEach(t => {
    tagOf(xml, t).forEach(n => { if (n.id) nodes[n.id] = { ...n, type: t }; });
  });
  const flows = tagOf(xml, 'sequenceFlow');

  // 规则1 流程ID
  const pid = /<process\b[^>]*id="([^"]*)"/.exec(xml);
  if (!pid || pid[1] !== 'expenseApproval') err('流程ID不是expenseApproval: ' + (pid ? pid[1] : 'none'));

  // 规则2 条件值白名单
  flows.forEach(f => {
    if (!f.cond) return;
    const isDecision = /decision/i.test(f.cond);
    condValues(f.cond).forEach(v => {
      const ok = v === 'pass' || v === 'review' || v === 'reject' || (isDecision && v === 'approve');
      if (!ok) err('非法条件值: ' + v + ' on ' + f.id);
    });
  });

  // 规则2b 三级审批链硬性校验：禁止旧单级节点，三个 defKey 与 assignee 变量必须齐备
  const getAttr = (attrs, name) => { const a = new RegExp(name + '="([^"]*)"').exec(attrs); return a ? a[1].trim() : ''; };
  const userTasks = tagOf(xml, 'userTask');
  const legacySingle = 'manual' + 'Review';
  userTasks.forEach(ut => {
    const uid = ut.id || '';
    const assignee = getAttr(ut.attrs, 'activiti:assignee');
    if (uid === legacySingle || assignee === 'reviewer') {
      err('检测到旧单级审批节点 ' + (uid || '?') + '，必须改为三级串行');
    }
  });
  [['managerReview', '${managerAssignee}'], ['financeReview', '${financeAssignee}'], ['cashierReview', '${cashierAssignee}']]
    .forEach(([defKey, expected]) => {
      const found = userTasks.find(ut => ut.id === defKey);
      if (!found) { err('缺少三级审批节点 ' + defKey); return; }
      const a = getAttr(found.attrs, 'activiti:assignee');
      if (a !== expected) err('节点 ' + defKey + ' 的 assignee 必须为 ' + expected + '（当前：' + (a || '空') + '）');
    });

  // 规则3 审核结论网关三分支齐全
  tagOf(xml, 'exclusiveGateway').forEach(gw => {
    const gid = gw.id;
    const vals = {}; let isDecisionGw = false;
    flows.forEach(f => {
      if (f.source === gid && f.cond) {
        if (/decision/i.test(f.cond)) isDecisionGw = true;
        condValues(f.cond).forEach(v => vals[v] = 1);
      }
    });
    if (isDecisionGw) return;
    if (!(vals.pass || vals.review || vals.reject)) return;
    const missing = ['pass','review','reject'].filter(v => !vals[v]);
    if (missing.length) err('审核结论网关缺分支 ' + missing.join('/') + ' on ' + gid);
  });

  // 规则4 人工审批后有decision分流
  function endIsApproved(n) {
    if (!n) return false;
    const id = (n.id || '').toLowerCase(), nm = n.name || '';
    return id.indexOf('approved') >= 0 || nm.indexOf('通过') >= 0 || nm.toLowerCase().indexOf('approv') >= 0;
  }
  tagOf(xml, 'userTask').forEach(ut => {
    const visited = {}, queue = [];
    let reachedOkEnd = false, hasDecisionGw = false;
    flows.forEach(f => { if (f.source === ut.id) queue.push(f.target); });
    while (queue.length) {
      const cur = queue.shift();
      if (!cur || visited[cur]) continue;
      visited[cur] = 1;
      const n = nodes[cur];
      if (!n) continue;
      if (n.type === 'exclusiveGateway') {
        const gvals = {};
        flows.forEach(f => { if (f.source === cur && f.cond) condValues(f.cond).forEach(v => gvals[v] = 1); });
        if (gvals.approve || (gvals.pass && gvals.reject)) { hasDecisionGw = true; continue; }
      }
      if (n.type === 'endEvent') { if (endIsApproved(n)) reachedOkEnd = true; continue; }
      flows.forEach(f => { if (f.source === cur) queue.push(f.target); });
    }
    if (reachedOkEnd && !hasDecisionGw) err('人工审批后无decision分流 on ' + ut.id);
  });

  // 规则5 断头路
  if (!tagOf(xml, 'startEvent').length) err('缺开始事件');
  if (!tagOf(xml, 'endEvent').length) err('缺结束事件');
  flows.forEach(f => {
    if (!nodes[f.source]) err('连线起点不存在: ' + f.source);
    if (!nodes[f.target]) err('连线终点不存在: ' + f.target);
  });
  const outCount = {};
  flows.forEach(f => { if (nodes[f.source]) outCount[f.source] = (outCount[f.source] || 0) + 1; });
  Object.keys(nodes).forEach(id => {
    const n = nodes[id];
    if (n.type === 'endEvent') return;
    if (!outCount[id]) err('节点无出线: ' + (n.name || id));
  });

  // 规则6 默认流（warning）
  tagOf(xml, 'exclusiveGateway').forEach(gw => {
    if (!gw.default) warn('网关未设默认流: ' + gw.id);
  });

  // Activiti 额外：默认流不能带 conditionExpression
  tagOf(xml, 'exclusiveGateway').forEach(gw => {
    if (!gw.default) return;
    const df = flows.find(f => f.id === gw.default);
    if (df && df.cond) err('默认流带条件(Activiti会拒绝): ' + gw.default);
  });

  console.log('\n=== ' + label + ' ===');
  console.log('errors:', errors.length, errors);
  console.log('warnings:', warnings.length, warnings);
  return errors.length === 0;
}

let ok = true;
ok = lint(extract('tiered'), '分级路由') && ok;
ok = lint(extract('risk'), '风险分层') && ok;
console.log('\nALL PASS:', ok);
process.exit(ok ? 0 : 1);
