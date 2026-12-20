(function () {
  'use strict';

  var V = window.Vue;
  var ref = V.ref, computed = V.computed, onMounted = V.onMounted;

  function requestId() {
    return Math.random().toString(36).slice(2, 10);
  }

  async function api(path, body) {
    var options = {
      headers: { 'Content-Type': 'application/json', 'X-Request-Id': requestId() }
    };
    if (body !== undefined) {
      options.method = 'POST';
      options.body = JSON.stringify(body);
    }
    var response = await fetch(path, options);
    var json = await response.json();
    if (json.code !== 200) {
      throw new Error(json.msg || ('HTTP ' + response.status));
    }
    return json;
  }

  function verdictText(v) {
    return { pass: '通过', review: '转人工复核', reject: '拒绝报销' }[v] || '待审核';
  }

  function money(v) {
    if (v === null || v === undefined || v === '') return '—';
    var n = Number(v);
    return isNaN(n) ? String(v) : '¥ ' + n.toFixed(2);
  }

  function clauseText(c) {
    return c.text || c.content || c.clause || c.section || '';
  }

  function clauseTitle(c) {
    return c.title || c.section || c.chunk_id || c.id || '制度条款';
  }

  function timeNow() {
    return new Date().toLocaleTimeString('zh-CN', { hour12: false });
  }

  var InvoiceTable = {
    props: { items: Array, selected: String },
    emits: ['select', 'reload'],
    setup: function (props) {
      var kw = ref('');
      var status = ref('all');
      var filtered = computed(function () {
        return props.items.filter(function (it) {
          var hit = !kw.value || (String(it.id || '') + String(it.label || '') + String(it.name || ''))
            .toLowerCase().indexOf(kw.value.toLowerCase()) >= 0;
          var v = it.report ? it.report.verdict : 'none';
          var okStatus = status.value === 'all' || v === status.value ||
            (status.value === 'none' && !it.report);
          return hit && okStatus;
        });
      });
      return { kw: kw, status: status, filtered: filtered, verdictText: verdictText, money: money };
    },
    template:
      '<div class="card">' +
      '<div class="card-head"><h2>费用单据台账</h2><span class="sub">共 {{ items.length }} 条 · 点击行发起 AI 审核</span></div>' +
      '<div class="filters">' +
      '<input class="ctl" placeholder="搜索单据编号 / 名称" v-model="kw">' +
      '<select class="ctl" v-model="status"><option value="all">全部状态</option><option value="none">未审核</option>' +
      '<option value="pass">已通过</option><option value="review">待复核</option><option value="reject">已拒绝</option></select>' +
      '<button class="btn" @click="$emit(\'reload\')">刷新台账</button>' +
      '<span class="mini-note" style="align-self:center">显示 {{ filtered.length }} 条 · 数据来自 Python AI 服务</span>' +
      '</div>' +
      '<table class="tbl"><thead><tr><th>单据编号</th><th>单据名称</th><th>来源</th><th>说明</th><th>审核结论</th><th>抽取方式</th></tr></thead>' +
      '<tbody><tr v-for="it in filtered" :key="it.id" :class="{sel: it.id === selected}" @click="$emit(\'select\', it)">' +
      '<td class="id-cell mono">{{ it.id }}</td><td>{{ it.label || it.name }}</td>' +
      '<td><span class="tag plain">{{ it.source || "—" }}</span></td>' +
      '<td style="color:var(--muted)">{{ it.note || "—" }}</td>' +
      '<td><span class="tag" :class="it.report ? it.report.verdict : \'plain\'">' +
      '{{ it.report ? verdictText(it.report.verdict) : "未审核" }}</span></td>' +
      '<td class="mono">{{ it.report && it.report.invoice ? it.report.invoice.extractor : "—" }}</td>' +
      '</tr>' +
      '<tr v-if="!filtered.length"><td class="empty" colspan="6">没有符合条件的单据</td></tr></tbody></table>' +
      '</div>'
  };

  var DetailDrawer = {
    props: { open: Boolean, item: Object, report: Object, tab: String, busy: Boolean },
    emits: ['close', 'audit', 'tab'],
    setup: function () {
      return { verdictText: verdictText, money: money, clauseText: clauseText, clauseTitle: clauseTitle };
    },
    template:
      '<div><div class="overlay" v-if="open" @click="$emit(\'close\')"></div>' +
      '<div class="drawer" :class="{open: open}">' +
      '<div class="drawer-head"><h3>单据审核详情</h3><span class="tag blue mono" v-if="item">{{ item.id }}</span>' +
      '<button class="x" @click="$emit(\'close\')">×</button></div>' +
      '<div class="tabs">' +
      '<button v-for="t in [[\'overview\',\'审核概览\'],[\'checks\',\'规则明细\'],[\'policy\',\'制度依据\'],[\'raw\',\'原始票据\']]" ' +
      ':key="t[0]" :class="{active: tab === t[0]}" @click="$emit(\'tab\', t[0])">{{ t[1] }}</button></div>' +
      '<div class="drawer-body" v-if="item">' +
      '<template v-if="report">' +
      '<div class="verdict-box" :class="report.verdict" v-if="tab === \'overview\'">' +
      '<div class="big">{{ verdictText(report.verdict) }}</div><div class="desc">{{ report.summary }}</div></div>' +
      '<template v-if="tab === \'overview\'">' +
      '<div class="stat-line"><span>抽取方式</span><b class="mono">{{ report.invoice ? report.invoice.extractor : "—" }}</b></div>' +
      '<div class="stat-line"><span>规则检查</span><b>{{ report.checks ? report.checks.length : 0 }} 项</b></div>' +
      '<div class="stat-line"><span>命中制度条款</span><b>{{ report.policy_refs ? report.policy_refs.length : 0 }} 条</b></div>' +
      '<div class="field-grid">' +
      '<div class="field"><small>发票号码</small><b class="mono">{{ report.invoice.number || "—" }}</b></div>' +
      '<div class="field"><small>开票日期</small><b class="mono">{{ report.invoice.issue_date || "—" }}</b></div>' +
      '<div class="field"><small>费用类别</small><b>{{ report.invoice.category || "—" }}</b></div>' +
      '<div class="field"><small>价税合计</small><b>{{ money(report.invoice.total) }}</b></div>' +
      '<div class="field"><small>销方</small><b>{{ report.invoice.seller || "—" }}</b></div>' +
      '<div class="field"><small>购方</small><b>{{ report.invoice.buyer || "—" }}</b></div>' +
      '</div>' +
      '<p class="mini-note" style="margin-top:14px">结论由 8 条确定性规则计算，模型只负责字段抽取与说明生成；本页数据经 Java 网关转发，请求带 X-Request-Id。</p>' +
      '</template>' +
      '<template v-if="tab === \'checks\'">' +
      '<div class="check-row" v-for="c in report.checks" :key="c.rule">' +
      '<span class="ico" :style="{color: c.passed ? \'var(--ok)\' : (c.severity === \'block\' ? \'var(--bad)\' : \'var(--warn)\')}">' +
      '{{ c.passed ? "●" : "▲" }}</span><div><div class="nm">{{ c.title }} <span class="mono" style="color:var(--muted);font-weight:400">{{ c.rule }}</span></div>' +
      '<div class="msg">{{ c.message }}</div></div></div>' +
      '</template>' +
      '<template v-if="tab === \'policy\'">' +
      '<div class="clause" v-for="(c,i) in report.policy_refs" :key="i"><b>{{ clauseTitle(c) }}</b>' +
      '<div style="margin-top:4px">{{ clauseText(c) }}</div>' +
      '<span class="src mono">{{ c.chunk_id || c.id || "制度库" }}</span></div>' +
      '<p class="mini-note" v-if="!report.policy_refs || !report.policy_refs.length">本次未命中额外制度条款。</p>' +
      '</template>' +
      '</template>' +
      '<template v-else>' +
      '<div class="verdict-box"><div class="big">尚未审核</div>' +
      '<div class="desc">点击底部「发起 AI 审核」，由 Java 网关调用 Python 服务生成完整报告。</div></div>' +
      '</template>' +
      '<template v-if="tab === \'raw\'"><textarea class="ctl" readonly :value="item.raw_text || \'\'"></textarea>' +
      '<p class="mini-note">演示数据为合成票据文本；真实系统可由 Java 侧 OCR 后传入。</p></template>' +
      '</div>' +
      '<div class="drawer-foot"><button class="btn" @click="$emit(\'close\')">关闭</button>' +
      '<button class="btn primary" :disabled="busy" @click="$emit(\'audit\', item)">{{ busy ? "审核中…" : "发起 AI 审核" }}</button></div>' +
      '</div></div>'
  };

  var AiPanel = {
    props: { flows: Array, defaultText: String },
    emits: ['toast', 'log'],
    setup: function (props, ctx) {
      var question = ref('差旅餐费报销的限额和时效要求是什么？');
      var answer = ref('');
      var sources = ref([]);
      var answerMode = ref('');
      var askBusy = ref(false);
      var flowId = ref('');
      var runState = ref(null);
      var flowBusy = ref(false);
      var flowStatus = ref('选择流程并运行，查看逐节点轨迹；命中 review 时会暂停等待人工复核。');

      async function ask() {
        if (!question.value.trim()) { ctx.emit('toast', '请输入问题', true); return; }
        askBusy.value = true;
        try {
          var json = await api('/api/rag/ask', { question: question.value.trim() });
          var d = json.data || {};
          answer.value = d.answer || '（无答案）';
          sources.value = d.sources || [];
          answerMode.value = d.mode || '';
          ctx.emit('log', 'RAG 问答', question.value.slice(0, 24), d.mode || 'ok');
          ctx.emit('toast', '问答完成 · ' + (d.mode || 'ok') + ' · ' + sources.value.length + ' 条引用');
        } catch (e) {
          ctx.emit('toast', '问答失败：' + e.message, true);
        } finally { askBusy.value = false; }
      }

      async function runFlow() {
        flowBusy.value = true;
        runState.value = null;
        flowStatus.value = '正在执行流程…';
        try {
          var json = await api('/api/workflow/run', {
            workflow_id: flowId.value,
            raw_text: props.defaultText || ''
          });
          runState.value = json.data;
          flowStatus.value = '流程 ' + (json.data.status || '') + ' · ' +
            (json.data.trace ? json.data.trace.length : 0) + ' 个节点 · 引擎 ' +
            (json.data.engine || 'local') + ' · run_id ' + (json.data.run_id || '');
          ctx.emit('log', '工作流执行', flowId.value || '默认流程', json.data.status || 'ok');
          ctx.emit('toast', '流程执行完成：' + (json.data.status || ''));
        } catch (e) {
          flowStatus.value = '执行失败：' + e.message;
          ctx.emit('toast', '工作流失败：' + e.message, true);
        } finally { flowBusy.value = false; }
      }

      async function resume(decision) {
        if (!runState.value) return;
        flowBusy.value = true;
        try {
          var json = await api('/api/workflow/resume', {
            run_id: runState.value.run_id, decision: decision, note: 'Vue 控制台人工复核'
          });
          runState.value = json.data;
          flowStatus.value = '人工复核已提交 · 流程 ' + (json.data.status || '');
          ctx.emit('log', '人工复核', decision, json.data.status || 'ok');
          ctx.emit('toast', '已提交人工复核：' + decision);
        } catch (e) {
          ctx.emit('toast', '复核失败：' + e.message, true);
        } finally { flowBusy.value = false; }
      }

      return {
        question: question, answer: answer, sources: sources, answerMode: answerMode,
        askBusy: askBusy, flowId: flowId, runState: runState, flowBusy: flowBusy,
        flowStatus: flowStatus, ask: ask, runFlow: runFlow, resume: resume,
        verdictText: verdictText
      };
    },
    template:
      '<div class="grid g2">' +
      '<div class="card"><div class="card-head"><h2>制度 RAG 问答</h2><span class="sub">检索 + 生成，附原文引用</span></div>' +
      '<div class="card-body">' +
      '<div style="display:flex;gap:8px"><input class="ctl" style="flex:1" v-model="question" placeholder="输入制度问题" @keyup.enter="ask">' +
      '<button class="btn primary" :disabled="askBusy" @click="ask">{{ askBusy ? "检索中…" : "提问" }}</button></div>' +
      '<p class="mini-note">答案限定只依据知识库片段生成，生成失败自动回退为抽取式答案；引用片段一并返回供核对。</p>' +
      '<div class="answer" v-if="answer">{{ answer }}</div>' +
      '<div class="answer" v-else style="color:var(--muted)">尚未提问。示例问题已预填，点击「提问」即可调用真实 RAG 链路。</div>' +
      '<div style="margin-top:8px" v-if="answerMode"><span class="tag blue mono">{{ answerMode }}</span> ' +
      '<span style="font-size:11px;color:var(--muted)">{{ sources.length }} 条引用</span></div>' +
      '<div class="source" v-for="(s,i) in sources" :key="i"><b class="mono">{{ s.chunk_id }}</b> · {{ s.title }} · {{ s.section }} ' +
      '<span style="color:var(--brand)">({{ Number(s.score).toFixed(3) }})</span><div>{{ s.text }}</div></div>' +
      '</div></div>' +
      '<div class="card"><div class="card-head"><h2>审核工作流</h2><span class="sub">JSON 驱动 · 可暂停</span></div>' +
      '<div class="card-body">' +
      '<div style="display:flex;gap:8px"><select class="ctl" style="flex:1" v-model="flowId">' +
      '<option value="">默认流程</option><option v-for="f in flows" :key="f.id" :value="f.id">{{ f.name }} ({{ f.nodes }} 节点)</option></select>' +
      '<button class="btn primary" :disabled="flowBusy" @click="runFlow">{{ flowBusy ? "执行中…" : "运行流程" }}</button></div>' +
      '<p class="mini-note">{{ flowStatus }}</p>' +
      '<div class="human-bar" v-if="runState && runState.status === \'paused\'">' +
      '<span>流程已暂停，等待人工审批（{{ verdictText(runState.verdict) }}）：</span>' +
      '<button class="btn sm" @click="resume(\'approve\')">通过</button>' +
      '<button class="btn sm" @click="resume(\'reject\')">驳回</button></div>' +
      '<div class="trace" v-if="runState && runState.trace">' +
      '<div class="trace-item" v-for="(t,i) in runState.trace" :key="i"><b>{{ t.label }}</b> ' +
      '<span class="tag plain mono">{{ t.type }}</span><small>{{ t.summary }} · {{ t.duration_ms }} ms · {{ t.status }}</small></div></div>' +
      '<div v-else style="border:1px dashed var(--line);border-radius:7px;padding:18px;text-align:center;color:var(--muted);font-size:12px">' +
      '暂无流程实例轨迹<br><span style="font-size:11px">运行后将展示抽取 → 规则 → 判定 → RAG → 说明 → 分支 → 回写</span></div>' +
      '<template v-if="runState">' +
      '<div class="stat-line"><span>编排引擎</span><b class="mono">{{ runState.engine || "local" }}</b></div>' +
      '<div class="stat-line" v-if="runState.checkpoint"><span>LangGraph 检查点</span>' +
      '<b class="mono">thread {{ runState.checkpoint.thread_id }} · next {{ runState.checkpoint.next.length }}</b></div>' +
      '</template>' +
      '<div class="clause" style="margin-top:12px" v-if="runState && runState.explanation"><b>审核说明</b><div style="margin-top:4px">{{ runState.explanation }}</div></div>' +
      '</div></div></div>'
  };

  var DocsPanel = {
    emits: ['toast', 'log'],
    setup: function (props, ctx) {
      var docs = ref([]);
      var docDir = ref('');
      var chunks = ref(null);
      var currentName = ref('');
      var editName = ref('');
      var editContent = ref('');
      var dirty = ref(false);
      var busy = ref(false);
      var isNew = ref(false);

      async function loadDocs() {
        try {
          var json = await api('/api/docs');
          docs.value = (json.data && json.data.docs) || [];
          docDir.value = (json.data && json.data.dir) || '';
        } catch (e) {
          ctx.emit('toast', '制度清单加载失败：' + e.message, true);
        }
      }

      async function openDoc(doc) {
        if (dirty.value && !window.confirm('当前文档有未保存修改，放弃并打开「' + doc.name + '」？')) return;
        busy.value = true;
        try {
          var json = await api('/api/docs/' + encodeURIComponent(doc.name));
          currentName.value = doc.name;
          editName.value = doc.name.replace(/\.md$/, '');
          editContent.value = (json.data && json.data.content) || '';
          dirty.value = false;
          isNew.value = false;
        } catch (e) {
          ctx.emit('toast', '读取失败：' + e.message, true);
        } finally { busy.value = false; }
      }

      function newDoc() {
        if (dirty.value && !window.confirm('当前文档有未保存修改，放弃并新建？')) return;
        currentName.value = '';
        editName.value = '';
        editContent.value = '';
        dirty.value = false;
        isNew.value = true;
      }

      function markDirty() { dirty.value = true; }

      async function saveDoc() {
        var name = editName.value.trim();
        if (!name) { ctx.emit('toast', '请填写文档名', true); return; }
        if (!editContent.value.trim()) { ctx.emit('toast', '文档内容不能为空', true); return; }
        if (window.confirm('保存后 AI 将立即用新内容重建制度索引（约数秒），继续？')) {
          busy.value = true;
          try {
            var json = await api('/api/docs', { name: name, content: editContent.value });
            chunks.value = json.data && json.data.chunks;
            dirty.value = false;
            isNew.value = false;
            currentName.value = (json.data && json.data.name) || name;
            await loadDocs();
            ctx.emit('log', '制度库', '保存 ' + currentName.value, 'chunks ' + (chunks.value == null ? '?' : chunks.value));
            ctx.emit('toast', '已保存并重建索引 · ' + (chunks.value == null ? '?' : chunks.value) + ' 切片');
          } catch (e) {
            ctx.emit('toast', '保存失败：' + e.message, true);
          } finally { busy.value = false; }
        }
      }

      async function removeDoc() {
        if (!currentName.value || isNew.value) return;
        if (!window.confirm('确定删除「' + currentName.value + '」？删除后立即从制度知识库移除。')) return;
        busy.value = true;
        try {
          var json = await api('/api/docs/delete', { name: currentName.value });
          chunks.value = json.data && json.data.chunks;
          ctx.emit('log', '制度库', '删除 ' + currentName.value, 'ok');
          ctx.emit('toast', '已删除并重建索引');
          currentName.value = '';
          editName.value = '';
          editContent.value = '';
          dirty.value = false;
          isNew.value = false;
          await loadDocs();
        } catch (e) {
          ctx.emit('toast', '删除失败：' + e.message, true);
        } finally { busy.value = false; }
      }

      async function rebuild() {
        busy.value = true;
        try {
          var json = await api('/api/docs/rebuild', {});
          chunks.value = json.data && json.data.chunks;
          ctx.emit('log', '制度库', '重建索引', 'chunks ' + (chunks.value == null ? '?' : chunks.value));
          ctx.emit('toast', '索引重建完成 · ' + (chunks.value == null ? '?' : chunks.value) + ' 切片');
        } catch (e) {
          ctx.emit('toast', '重建失败：' + e.message, true);
        } finally { busy.value = false; }
      }

      (function init() {
        loadDocs().then(function () {
          if (docs.value.length) openDoc(docs.value[0]);
        });
      })();

      return {
        docs: docs, docDir: docDir, chunks: chunks, currentName: currentName,
        editName: editName, editContent: editContent, dirty: dirty, busy: busy, isNew: isNew,
        openDoc: openDoc, newDoc: newDoc, saveDoc: saveDoc, removeDoc: removeDoc,
        rebuild: rebuild, markDirty: markDirty, loadDocs: loadDocs
      };
    },
    template:
      '<div class="grid g2" style="grid-template-columns:280px 1fr;align-items:start">' +
      '<div class="card"><div class="card-head"><h2>制度文档</h2><span class="sub">{{ docs.length }} 篇</span></div>' +
      '<div class="card-body" style="padding:8px">' +
      '<button class="btn sm" style="width:100%" @click="newDoc">＋ 新建制度</button>' +
      '<div class="doc-item" v-for="d in docs" :key="d.name" :class="{active: currentName === d.name && !isNew}" @click="openDoc(d)">' +
      '<b>{{ d.title }}</b><small class="mono">{{ d.updated }} · {{ d.size }} B</small></div>' +
      '<p class="mini-note" style="margin-top:8px">目录：<span class="mono" style="font-size:10px">{{ docDir }}</span></p>' +
      '<div class="stat-line" v-if="chunks !== null"><span>向量索引切片</span><b>{{ chunks }}</b></div>' +
      '<button class="btn sm" style="width:100%;margin-top:6px" :disabled="busy" @click="rebuild">↻ 手动重建索引</button>' +
      '<p class="mini-note">文档被外部工具直接修改后，可点此强制让知识库与磁盘重新同步。</p>' +
      '</div></div>' +
      '<div class="card"><div class="card-head"><h2>{{ isNew ? "新建制度文档" : (currentName || "选择左侧文档") }}</h2>' +
      '<span class="sub">{{ dirty ? "有未保存修改" : "Markdown" }}</span></div>' +
      '<div class="card-body">' +
      '<div style="display:flex;gap:8px;margin-bottom:8px">' +
      '<input class="ctl" style="flex:1" v-model="editName" placeholder="文档名，如 overtime_meal_rule" @input="markDirty">' +
      '<span class="tag plain mono" style="align-self:center">.md</span></div>' +
      '<textarea class="ctl doc-editor" v-model="editContent" placeholder="# 制度标题&#10;&#10;正文写入具体条款，RAG 会按 ~260 字切片入库…" @input="markDirty"></textarea>' +
      '<div style="display:flex;gap:8px;margin-top:10px">' +
      '<button class="btn primary" :disabled="busy" @click="saveDoc">{{ busy ? "处理中…" : "保存并重建索引" }}</button>' +
      '<button class="btn" :disabled="busy || !currentName || isNew" @click="removeDoc">删除文档</button>' +
      '<button class="btn" :disabled="busy || !currentName || isNew" @click="openDoc({name: currentName})">放弃修改</button>' +
      '</div>' +
      '<p class="mini-note">保存 / 删除后 Python 服务会立即重建向量索引，正在进行的审批流程实例与查重指纹不受影响；未启动的流程首次运行时自动加载新制度。</p>' +
      '</div></div></div>'
  };

  var App = {
    components: { 'invoice-table': InvoiceTable, 'detail-drawer': DetailDrawer, 'ai-panel': AiPanel, 'docs-panel': DocsPanel },
    setup: function () {
      var view = ref('dashboard');
      var health = ref(null);
      var invoices = ref([]);
      var flows = ref([]);
      var records = ref({});
      var auditOrder = ref([]);
      var logs = ref([]);
      var activeId = ref('');
      var drawerOpen = ref(false);
      var drawerTab = ref('overview');
      var busy = ref(false);
      var loading = ref(true);
      var toastMsg = ref('');
      var toastErr = ref(false);
      var toastShown = ref(false);
      var toastTimer = null;
      var lastRequestId = ref('');

      var views = [
        { id: 'dashboard', name: '工作台概览', icon: '▦' },
        { id: 'invoices', name: '费用单据审核', icon: '▤' },
        { id: 'ai', name: 'AI 能力中心', icon: '◇' },
        { id: 'docs', name: '制度库管理', icon: '▣' },
        { id: 'system', name: '接口与链路', icon: '⚙' }
      ];

      function toast(msg, isErr) {
        toastMsg.value = msg;
        toastErr.value = !!isErr;
        toastShown.value = true;
        if (toastTimer) clearTimeout(toastTimer);
        toastTimer = setTimeout(function () { toastShown.value = false; }, 3200);
      }

      function log(moduleName, action, result) {
        logs.value.unshift({ time: timeNow(), module: moduleName, action: action, result: result });
        if (logs.value.length > 80) logs.value.length = 80;
      }

      async function load() {
        loading.value = true;
        try {
          var board = await api('/api/dashboard');
          health.value = board.data;
          lastRequestId.value = board.requestId;
          if (board.degraded) toast('AI 服务降级中', true);
        } catch (e) {
          health.value = null;
          toast('网关不可用：' + e.message, true);
        }
        try {
          var inv = await api('/api/invoices');
          invoices.value = inv.data.invoices || [];
          lastRequestId.value = inv.requestId;
        } catch (e) {
          invoices.value = [];
          toast('台账加载失败：' + e.message, true);
        }
        try {
          var wf = await api('/api/workflows');
          flows.value = wf.data.workflows || [];
        } catch (e) {
          flows.value = [];
        }
        loading.value = false;
      }

      var tableItems = computed(function () {
        return invoices.value.map(function (it) {
          var copy = Object.assign({}, it);
          copy.report = records.value[it.id] || null;
          return copy;
        });
      });

      var currentItem = computed(function () {
        return invoices.value.find(function (it) { return it.id === activeId.value; }) || null;
      });

      var currentReport = computed(function () {
        return records.value[activeId.value] || null;
      });

      var selectedText = computed(function () {
        if (currentItem.value && currentItem.value.raw_text) return currentItem.value.raw_text;
        if (invoices.value.length) return invoices.value[0].raw_text || '';
        return '发票代码: 011002100111\n发票号码: 02400210011100000001\n开票日期: 2026-11-20\n价税合计: 300.00';
      });

      var counts = computed(function () {
        var c = { pass: 0, review: 0, reject: 0 };
        Object.keys(records.value).forEach(function (k) {
          var v = records.value[k].verdict;
          if (c[v] !== undefined) c[v] += 1;
        });
        return c;
      });

      async function auditOne(item) {
        if (!item) return;
        busy.value = true;
        try {
          var json = await api('/api/audit', {
            raw_text: item.raw_text || '', source: item.name || item.id, invoice_id: item.id
          });
          var next = Object.assign({}, records.value);
          next[item.id] = json.data;
          records.value = next;
          if (auditOrder.value.indexOf(item.id) < 0) auditOrder.value.unshift(item.id);
          lastRequestId.value = json.requestId;
          drawerTab.value = 'overview';
          log('单据审核', item.id, json.data.verdict + (json.degraded ? ' (降级)' : ''));
          toast(json.degraded ? '已降级为转人工复核' : ('审核完成：' + verdictText(json.data.verdict)), json.degraded);
        } catch (e) {
          toast('审核失败：' + e.message, true);
        } finally { busy.value = false; }
      }

      function selectRow(item) {
        activeId.value = item.id;
        drawerOpen.value = true;
        drawerTab.value = item.report ? 'overview' : 'raw';
      }

      function openById(id) {
        var it = invoices.value.find(function (x) { return x.id === id; });
        if (it) { selectRow(it); }
        else { activeId.value = id; drawerOpen.value = true; }
      }

      function go(id) {
        view.value = id;
        window.location.hash = id;
      }

      var aiOnline = computed(function () {
        return !!(health.value && health.value.ai_reachable);
      });

      var viewTitle = computed(function () {
        var found = views.find(function (v) { return v.id === view.value; });
        return found ? found.name : '工作台概览';
      });

      onMounted(function () {
        var hash = window.location.hash.replace('#', '');
        if (views.some(function (v) { return v.id === hash; })) view.value = hash;
        load();
      });

      return {
        view: view, views: views, viewTitle: viewTitle, health: health, invoices: invoices,
        flows: flows, records: records, auditOrder: auditOrder, logs: logs, activeId: activeId,
        drawerOpen: drawerOpen, drawerTab: drawerTab, busy: busy, loading: loading,
        toastMsg: toastMsg, toastErr: toastErr, toastShown: toastShown, toast: toast,
        lastRequestId: lastRequestId, tableItems: tableItems, currentItem: currentItem,
        currentReport: currentReport, selectedText: selectedText, counts: counts,
        aiOnline: aiOnline, load: load, go: go, auditOne: auditOne, selectRow: selectRow,
        openById: openById, log: log, verdictText: verdictText, money: money
      };
    },
    template:
      '<div class="stack"><div class="shell">' +
      '<aside class="side"><div class="logo"><span class="mark">审</span><div><b>业财 AI 审核中台</b><small>Java · Vue · Python</small></div></div>' +
      '<div class="nav-group">业务管理</div>' +
      '<div class="nav-item" v-for="v in views" :key="v.id" :class="{active: view === v.id}" @click="go(v.id)">' +
      '<span class="ico">{{ v.icon }}</span><span>{{ v.name }}</span>' +
      '<span class="cnt" v-if="v.id === \'invoices\'">{{ invoices.length }}</span></div>' +
      '<div class="nav-group">运行环境</div>' +
      '<div class="nav-item" style="cursor:default"><span class="ico">◉</span><span>Vue 3 → Java :8080</span></div>' +
      '<div class="nav-item" style="cursor:default"><span class="ico">◉</span><span>Python AI :8000</span></div>' +
      '<div class="side-foot">契约 v1 · 合成演示数据<br>结论由确定性规则产生<br>requestId: <span class="mono">{{ lastRequestId || "—" }}</span></div>' +
      '</aside>' +
      '<div class="main"><div class="topbar">' +
      '<div class="crumb">审核中台 / <b>{{ viewTitle }}</b></div>' +
      '<div class="top-right"><span class="env">本地演示环境</span>' +
      '<span class="status"><span class="dot" :class="aiOnline ? \'on\' : \'\'"></span>{{ aiOnline ? "AI 服务在线" : "AI 服务离线" }}</span>' +
      '<button class="btn sm" @click="load">刷新</button><span class="avatar">审</span></div></div>' +
      '<div class="content">' +
      '<div class="page-head"><div><h1>{{ viewTitle }}</h1>' +
      '<p>Java 业务网关统一收口，Vue 只调同源接口；规则、RAG 与工作流由 Python AI 服务执行。</p></div>' +
      '<div class="actions"><button class="btn" @click="go(\'invoices\')">进入单据台账</button>' +
      '<button class="btn primary" @click="go(\'ai\')">AI 能力演示</button></div></div>' +

      '<div v-if="view === \'dashboard\'">' +
      '<div class="grid g4" style="margin-bottom:14px">' +
      '<div class="card"><div class="card-body kpi"><span class="label">台账单据总数</span><b class="num">{{ invoices.length }}</b>' +
      '<span class="foot">来自 Python /api/invoices</span><div class="bar"><i style="width:100%"></i></div></div></div>' +
      '<div class="card"><div class="card-body kpi"><span class="label">本次会话已审</span><b class="num">{{ auditOrder.length }}</b>' +
      '<span class="foot">按需审核，不预生成结论</span><div class="bar"><i style="width:55%"></i></div></div></div>' +
      '<div class="card"><div class="card-body kpi"><span class="label">需人工复核</span><b class="num">{{ counts.review }}</b>' +
      '<span class="foot">review 结论进入待办</span><div class="bar"><i style="width:35%;background:var(--warn)"></i></div></div></div>' +
      '<div class="card"><div class="card-body kpi"><span class="label">推理模式</span>' +
      '<b class="num" style="font-size:18px">{{ health && health.ai ? (health.ai.ai_mode || "—") : "—" }}</b>' +
      '<span class="foot">{{ health && health.ai && health.ai.rag ? health.ai.rag.embedder : "未连接" }} · {{ health && health.ai && health.ai.rag ? health.ai.rag.chunks : 0 }} 切片</span>' +
      '<div class="bar"><i :style="{width: aiOnline ? \'100%\' : \'10%\', background: aiOnline ? \'var(--ok)\' : \'var(--bad)\'}"></i></div></div></div>' +
      '</div>' +
      '<div class="grid g2">' +
      '<div class="card"><div class="card-head"><h2>服务调用链路</h2><span class="sub">三端职责</span></div><div class="card-body">' +
      '<div class="chain"><div class="step" v-for="(s,i) in (health && health.chain ? health.chain : [\'Vue 3 前端\',\'Java 网关 :8080\',\'Python AI 服务 :8000\',\'LLM / Embedding\'])" :key="i">' +
      '<b>{{ s }}</b><small>{{ [\'浏览器展示\',\'鉴权 / 转发 / 降级\',\'规则 / RAG / 工作流\',\'抽取 / 向量 / 生成\'][i] }}</small></div></div>' +
      '<div class="stat-line"><span>Java 技术栈</span><b>{{ health && health.java ? health.java.stack : "—" }}</b></div>' +
      '<div class="stat-line"><span>AI 服务契约</span><b class="mono">{{ health && health.ai ? health.ai.contract : "—" }}</b></div>' +
      '<div class="stat-line"><span>不对浏览器开放</span><b class="mono" style="font-size:11px">/api/reset · POST /api/mode</b></div>' +
      '<div class="stat-line"><span>最近请求 ID</span><b class="mono">{{ lastRequestId || "—" }}</b></div>' +
      '</div></div>' +
      '<div class="card"><div class="card-head"><h2>最近审核记录</h2><span class="sub">本次会话</span></div>' +
      '<div class="card-body" style="padding:0"><table class="tbl"><thead><tr><th>时间</th><th>单据编号</th><th>结论</th><th>抽取方式</th></tr></thead>' +
      '<tbody><tr v-for="id in auditOrder.slice(0,6)" :key="id" @click="openById(id)">' +
      '<td class="mono">{{ (logs.find(l => l.action === id) || {}).time || "—" }}</td><td class="mono">{{ id }}</td>' +
      '<td><span class="tag" :class="records[id].verdict">{{ verdictText(records[id].verdict) }}</span></td>' +
      '<td class="mono">{{ records[id].invoice ? records[id].invoice.extractor : "—" }}</td></tr>' +
      '<tr v-if="!auditOrder.length"><td class="empty" colspan="4">还没有审核记录，去「费用单据审核」点任意一行即可</td></tr>' +
      '</tbody></table></div></div></div></div>' +

      '<div v-if="view === \'invoices\'"><invoice-table :items="tableItems" :selected="activeId" @select="selectRow" @reload="load"></invoice-table>' +
      '<p class="mini-note" style="margin-top:10px">判定口径：LLM 仅用于字段抽取与说明生成，8 条规则由 Python 确定性引擎判定；Java 网关在 AI 服务不可用时统一降级为 review，不阻断流程。</p></div>' +

      '<div v-if="view === \'ai\'"><ai-panel :flows="flows" :default-text="selectedText" @toast="toast" @log="log"></ai-panel>' +
      '<div class="card" style="margin-top:14px"><div class="card-head"><h2>结论路由规则</h2><span class="sub">确定性，不由模型决定</span></div>' +
      '<div class="card-body"><div class="route-row"><span class="tag pass">通过</span><span>无 block 且无 warn 命中</span><b>自动放行</b></div>' +
      '<div class="route-row"><span class="tag review">转人工复核</span><span>命中 warn 级规则，或 AI 服务降级</span><b>暂停等待审批</b></div>' +
      '<div class="route-row"><span class="tag reject">拒绝报销</span><span>命中 block 级规则</span><b>退回经办人</b></div></div></div></div>' +

      '<div v-if="view === \'docs\'"><docs-panel @toast="toast" @log="log"></docs-panel></div>' +

      '<div v-if="view === \'system\'"><div class="grid g2">' +
      '<div class="card"><div class="card-head"><h2>Java 网关</h2><span class="sub">Spring Boot 2.5.14 / Java 8</span></div>' +
      '<div class="card-body"><div class="stat-line"><span>服务名</span><b class="mono">{{ health && health.java ? health.java.service : "—" }}</b></div>' +
      '<div class="stat-line"><span>职责</span><b>{{ health && health.java ? health.java.role : "—" }}</b></div>' +
      '<div class="stat-line"><span>AI 服务可达</span><b>{{ aiOnline ? "是" : "否" }}</b></div>' +
      '<div class="stat-line"><span>降级策略</span><b>审核失败 → review</b></div>' +
      '<p class="mini-note">浏览器不直连 Python：鉴权、字段映射、超时与审计都由 Java 网关收口。管理端点不对外暴露。</p>' +
      '</div></div>' +
      '<div class="card"><div class="card-head"><h2>Python AI 服务</h2><span class="sub">REST 契约 v1</span></div>' +
      '<div class="card-body"><div class="stat-line"><span>状态</span><b>{{ health && health.ai ? health.ai.status : "—" }}</b></div>' +
      '<div class="stat-line"><span>推理模式</span><b class="mono">{{ health && health.ai ? health.ai.ai_mode : "—" }}</b></div>' +
      '<div class="stat-line"><span>工作流引擎</span><b class="mono">{{ health && health.ai && health.ai.workflow ? health.ai.workflow.backend : "—" }}</b></div>' +
      '<div class="stat-line"><span>RAG 编排</span><b class="mono">{{ health && health.ai && health.ai.rag ? (health.ai.rag.backend || "—") : "—" }}</b></div>' +
      '<div class="stat-line"><span>向量引擎</span><b class="mono">{{ health && health.ai && health.ai.rag ? health.ai.rag.embedder : "—" }}</b></div>' +
      '<div class="stat-line"><span>知识库切片</span><b>{{ health && health.ai && health.ai.rag ? health.ai.rag.chunks : 0 }}</b></div>' +
      '<div class="stat-line" v-for="(v,k) in (health && health.ai && health.ai.endpoints ? health.ai.endpoints : {})" :key="k">' +
      '<span class="mono">{{ k }}</span><b class="mono" style="font-size:11px">{{ v }}</b></div>' +
      '</div></div></div>' +
      '<div class="card" style="margin-top:14px"><div class="card-head"><h2>会话操作日志</h2><span class="sub">{{ logs.length }} 条</span></div>' +
      '<div class="card-body" style="padding:0"><table class="tbl"><thead><tr><th>时间</th><th>模块</th><th>操作</th><th>结果</th></tr></thead>' +
      '<tbody><tr v-for="(l,i) in logs" :key="i"><td class="mono">{{ l.time }}</td><td>{{ l.module }}</td>' +
      '<td class="mono">{{ l.action }}</td><td><span class="tag plain">{{ l.result }}</span></td></tr>' +
      '<tr v-if="!logs.length"><td class="empty" colspan="4">暂无操作记录</td></tr></tbody></table></div></div></div>' +

      '</div></div></div>' +
      '<detail-drawer :open="drawerOpen" :item="currentItem" :report="currentReport" :tab="drawerTab" :busy="busy" ' +
      '@close="drawerOpen = false" @audit="auditOne" @tab="drawerTab = $event"></detail-drawer>' +
      '<div class="toast" :class="{show: toastShown, err: toastErr}">{{ toastMsg }}</div>' +
      '</div>'
  };

  V.createApp(App).mount('#app');
})();
