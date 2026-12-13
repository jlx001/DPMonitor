// Report page errors back to the Python host for diagnostics.
window.onerror = function(msg, src, line, col, err) {
  try {
    if (window.pywebview && window.pywebview.api && window.pywebview.api.log_js) {
      window.pywebview.api.log_js(String(msg) + ' @' + line + ':' + col);
    }
  } catch (ignore) {}
  return false;
};
window.addEventListener('unhandledrejection', function(event) {
  try {
    var reason = event.reason;
    var text = reason && reason.message ? reason.message : String(reason);
    if (window.pywebview && window.pywebview.api && window.pywebview.api.log_js) {
      window.pywebview.api.log_js('promise: ' + text);
    }
  } catch (ignore) {}
});

// ===== DeepSeek Usage Monitor =====
var api = null;

function initWhenReady() {
  if (window.pywebview && window.pywebview.api) { api = window.pywebview.api; setupApp(); }
  else { setTimeout(initWhenReady, 50); }
}
document.addEventListener('DOMContentLoaded', function() { initWhenReady(); });

function setupApp() {

var I = {
  download: '<polyline points="8 17 12 21 16 17"/><line x1="12" y1="12" x2="12" y2="21"/><path d="M20.88 18.09A5 5 0 0 0 18 9h-1.26A8 8 0 1 0 3 16.29"/>',
  target: '<circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="6"/><circle cx="12" cy="12" r="2"/>',
  activity: '<polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/>',
  zap: '<polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/>',
};
function S(name, s) {
  s = s || 14;
  return '<svg width="'+s+'" height="'+s+'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'+(I[name]||I.activity)+'</svg>';
}
function K(n) { if (n==null||isNaN(n)) return '--'; if (n>=1e9) return (n/1e9).toFixed(1)+'B'; if (n>=1e6) return (n/1e6).toFixed(1)+'M'; if (n>=1e4) return (n/1e3).toFixed(1)+'K'; return n.toLocaleString(); }
function M(n) { return (n==null||isNaN(n))?'--':'￥'+n.toFixed(2); }
// Show the platform's own model names; the slug only keys DOM ids.
function modelLabel(name) { return name || ''; }
// A model the platform reports no usage for today stays off the panel.
function modelUsedToday(entry) {
  if (!entry) return false;
  if (Number(entry.cost||0) > 0) return true;
  return Number(entry.input_tokens_cache_hit||0) > 0
    || Number(entry.input_tokens_cache_miss||0) > 0
    || Number(entry.output_tokens||0) > 0;
}
function modelIds(names) {
  var ids = [], seen = {};
  for (var i=0;i<names.length;i++) {
    var slug = String(names[i]).replace(/[^a-zA-Z0-9]+/g,'_');
    if (seen[slug]) slug = slug+'_'+i;
    seen[slug] = true;
    ids.push(slug);
  }
  return ids;
}
// Today's totals come from the platform's per-model day rows, so the panel
// and the platform's own usage page agree on both tokens and requests.
function renderTodayUsage(todayModels) {
  var tokensBox = document.getElementById('todayTokens');
  var requestsBox = document.getElementById('todayRequests');
  if (!tokensBox || !requestsBox) return;
  if (!todayModels) {
    tokensBox.textContent = '--';
    requestsBox.textContent = '--';
    return;
  }
  var tokenTotal = 0, requestTotal = 0;
  for (var name in todayModels) {
    var entry = todayModels[name] || {};
    tokenTotal += (entry.input_tokens_cache_hit||0)
      + (entry.input_tokens_cache_miss||0) + (entry.output_tokens||0);
    requestTotal += entry.requests||0;
  }
  tokensBox.textContent = K(tokenTotal);
  requestsBox.textContent = String(requestTotal);
}

// Model names are whatever the platform reports; only hidden ones are kept
// here so renamed or newly added models show up on their own.
var hiddenModels = [];
var allModelNames = [];
var chart = null, timer = null;
var allChartData = [];
var chartMode = 'week';
var activeSkId = null;
var skListCache = [];
var recentTimer = null, clearArmed = false, clearResetTimer = null;

function showPanel(name) {
  document.getElementById('mainPanel').style.display = name==='main'?'block':'none';
  document.getElementById('settingsPanel').style.display = name==='settings'?'block':'none';
  document.getElementById('skPanel').style.display = name==='sk'?'block':'none';
  if (name==='settings') loadForm();
  if (name==='sk') loadSkPanel();
}
window.showPanel = showPanel;

// ===== Data =====
function fetchWebData() {
  api.get_usage_data().then(function(d) {
    if (!d) return renderAll({});
    if (d.error && d.error==='no_token') return renderAll({});
    renderAll(d);
  }).catch(function(){ renderAll({}); });
  refreshRecentConversations();
}

function refreshRecentConversations() {
  api.get_conversations().then(renderRecentConversations)
    .catch(function(){});
}

function startRecentTimer(sec) {
  if (recentTimer) clearInterval(recentTimer);
  recentTimer = setInterval(refreshRecentConversations,
                            (sec || 5) * 1000);
}

function refreshData() {
  if (activeSkId!==null && !isMainSk(activeSkId)) {
    // The SK view reads its balance and today's totals from the pool call and
    // its model detail from the detail call, so refresh the pool first.
    var skId = activeSkId;
    renderSkTabs(function(){ loadSkDetail(skId); });
    return;
  }
  fetchWebData();
  renderSkTabs();
}
window.refreshData = refreshData;

function renderAll(d) {
  var b = d.balance || {}, u = d.usage || {};

  var el = document.getElementById('balanceValue');
  var v = b.total_balance;
  el.textContent = b.error ? '--' : M(v);
  el.className = 'overview-balance' + (v<10?' danger':v<50?' warning':'');
  document.getElementById('dailyCost').textContent = M(u.daily_cost);
  document.getElementById('monthlyCost').textContent = M(u.monthly_cost);
  renderTodayUsage(u.today_models);

  var models = u.models || {}, todayModels = u.today_models || {};
  allModelNames = [];
  for (var name in models) allModelNames.push(name);
  var shownModels = [];
  for (var si=0;si<allModelNames.length;si++) {
    var candidate = allModelNames[si];
    if (hiddenModels.indexOf(candidate)>=0) continue;
    if (!modelUsedToday(todayModels[candidate])) continue;
    shownModels.push(candidate);
  }
  var savedToggles = {};
  document.querySelectorAll('.mtg.active').forEach(function(b){savedToggles[b.dataset.mid]=b.dataset.mode});
  var shownIds = modelIds(shownModels);
  var h = '';
  for (var i=0;i<shownModels.length;i++) {
    var mk = shownModels[i];
    var ms = models[mk] || {}, ts = todayModels[mk] || {};
    var lbl = modelLabel(mk);
    var mid = shownIds[i];
    h += '<div class="card model-card">';
    h += '<div class="model-name-row">';
    h += '<span class="model-name-title">'+S('zap',18)+' '+esc(lbl)+'</span>';
    h += '<div class="chart-toggle">';
    h += '<button class="chart-tg mtg active" data-mid="'+mid+'" data-mode="today">今日</button>';
    h += '<button class="chart-tg mtg" data-mid="'+mid+'" data-mode="month">本月</button>';
    h += '</div></div>';
    h += '<div class="model-panel" id="mp_'+mid+'_month" style="display:none">';
    h += '<div class="model-grid">';
    h += '<div class="token-item"><div class="token-label">'+S('download',12)+' 输入·缓存命中</div><div class="token-value">'+K(ms.input_tokens_cache_hit)+'</div></div>';
    h += '<div class="token-item"><div class="token-label">'+S('download',12)+' 输入·缓存未命中</div><div class="token-value">'+K(ms.input_tokens_cache_miss)+'</div></div>';
    h += '</div><div class="model-full">';
    h += '<div class="token-item"><div class="token-label">'+S('activity',12)+' 输出 token</div><div class="token-value">'+K(ms.output_tokens)+'</div></div>';
    h += '<div class="token-item"><div class="token-label">'+S('target',12)+' 缓存命中率</div><div class="token-value"><span class="hit-badge '+(ms.hit_rate>=80?'high':(ms.hit_rate>=50?'mid':''))+'">'+S('target',14)+' '+(ms.hit_rate||0)+'%</span></div></div>';
    h += '</div></div>';
    var tTotal = (ts.input_tokens_cache_hit||0) + (ts.input_tokens_cache_miss||0);
    var tRate = tTotal>0 ? Math.round((ts.input_tokens_cache_hit||0)/tTotal*1000)/10 : 0;
    h += '<div class="model-panel" id="mp_'+mid+'_today">';
    h += '<div class="model-grid">';
    h += '<div class="token-item"><div class="token-label">'+S('download',12)+' 输入·缓存命中</div><div class="token-value">'+K(ts.input_tokens_cache_hit)+'</div></div>';
    h += '<div class="token-item"><div class="token-label">'+S('download',12)+' 输入·缓存未命中</div><div class="token-value">'+K(ts.input_tokens_cache_miss)+'</div></div>';
    h += '</div><div class="model-full">';
    h += '<div class="token-item"><div class="token-label">'+S('activity',12)+' 输出 token</div><div class="token-value">'+K(ts.output_tokens)+'</div></div>';
    h += '<div class="token-item"><div class="token-label">'+S('target',12)+' 缓存命中率</div><div class="token-value"><span class="hit-badge '+(tRate>=80?'high':(tRate>=50?'mid':''))+'">'+S('target',14)+' '+tRate+'%</span></div></div>';
    h += '</div></div>';
    h += '</div>';
  }
  if (!shownModels.length) {
    h = '<div class="card"><div class="sk-hint">今日暂无模型用量记录——'+
        '有调用后自动出现。</div></div>';
  }
  document.getElementById('modelCards').innerHTML = h;
  for (var mid in savedToggles) {
    var mode = savedToggles[mid];
    var monthPanel = document.getElementById('mp_'+mid+'_month');
    var todayPanel = document.getElementById('mp_'+mid+'_today');
    if (!monthPanel || !todayPanel) continue;
    monthPanel.style.display = mode==='month'?'block':'none';
    todayPanel.style.display = mode==='today'?'block':'none';
    document.querySelectorAll('.mtg[data-mid="'+mid+'"]').forEach(function(b){b.classList.remove('active')});
    var tb = document.querySelector('.mtg[data-mid="'+mid+'"][data-mode="'+mode+'"]');
    if (tb) tb.classList.add('active');
  }
  document.querySelectorAll('.mtg').forEach(function(btn){
    btn.addEventListener('click', function(){
      var mid = this.dataset.mid;
      var mode = this.dataset.mode;
      var monthPanel = document.getElementById('mp_'+mid+'_month');
      var todayPanel = document.getElementById('mp_'+mid+'_today');
      if (!monthPanel || !todayPanel) return;
      monthPanel.style.display = mode==='month'?'block':'none';
      todayPanel.style.display = mode==='today'?'block':'none';
      document.querySelectorAll('.mtg[data-mid="'+mid+'"]').forEach(function(b){b.classList.remove('active')});
      this.classList.add('active');
    });
  });

  allChartData = u.daily_breakdown || [];
  window.__chartData = allChartData;
  renderChart();
}

// ===== Per-SK tabs =====
function isMainSk(skId) {
  if (!skListCache.length) return true;
  var mainId = null;
  for (var i=0;i<skListCache.length;i++) {
    if (skListCache[i].is_platform) { mainId = skListCache[i].id; break; }
  }
  if (mainId===null && skListCache.length) mainId = skListCache[0].id;
  return skId===mainId;
}

function mainSkId() {
  if (!skListCache.length) return null;
  for (var i=0;i<skListCache.length;i++) {
    if (skListCache[i].is_platform) return skListCache[i].id;
  }
  return skListCache[0].id;
}

function renderSkTabs(afterRefresh) {
  api.get_sk_pool().then(function(list){
    skListCache = list||[];
    buildSkTabs();
    renderManualNextSk();
    if (afterRefresh) afterRefresh();
  }).catch(function(){
    document.getElementById('skTabs').innerHTML =
      '<button class="sk-tab" onclick="retrySkTabs()">SK 加载失败，点击重试</button>';
  });
}
window.retrySkTabs = renderSkTabs;

function renderManualNextSk() {
  api.get_usage_snapshot().then(function(snapshot){
    var select = document.getElementById('manualNextSk');
    if (!select || !snapshot) return;
    var h = '<option value="">自动调度</option>';
    var items = snapshot.sk_items || [];
    for (var i=0;i<items.length;i++) {
      var item = items[i];
      if (!item.enabled) continue;
      h += '<option value="'+esc(item.id)+'">'+esc(item.name||item.id)+'</option>';
    }
    select.innerHTML = h;
    select.value = snapshot.manual_next_sk_id || '';
  }).catch(function(){});
}

function buildSkTabs() {
  var h = '';
  if (!skListCache.length) {
    h = '<button class="sk-tab active" data-sk="">主账号</button>';
    activeSkId = null;
  } else {
    if (activeSkId===null) activeSkId = mainSkId();
    for (var j=0;j<skListCache.length;j++) {
      var s = skListCache[j];
      var cls = 'sk-tab' + (activeSkId===s.id ? ' active' : '');
      var badge = isMainSk(s.id) ? '<span class="sk-tab-badge">主</span>' : '';
      h += '<button class="'+cls+'" data-sk="'+esc(s.id)+'">'+
           esc(s.name||s.id)+badge+'</button>';
    }
  }
  document.getElementById('skTabs').innerHTML = h;
  document.querySelectorAll('.sk-tab').forEach(function(btn){
    btn.addEventListener('click', function(){
      activeSkId = this.dataset.sk || null;
      document.querySelectorAll('.sk-tab').forEach(function(b){b.classList.remove('active')});
      this.classList.add('active');
      applySkView();
    });
  });
  applySkView();
}

var _currentView = 'main';

function applySkView() {
  var platform = (activeSkId===null) || isMainSk(activeSkId);
  document.getElementById('platformView').style.display =
    platform ? 'block' : 'none';
  document.getElementById('skDetailView').style.display =
    platform ? 'none' : 'block';
  var viewKey = platform ? 'main' : ('sk:'+activeSkId);
  if (viewKey === _currentView) return;
  _currentView = viewKey;
  if (platform) refreshData();
  else loadSkDetail(activeSkId);
}

function skStatusHtml(s) {
  if (s.suspended) return '<span class="status-badge error">熔断</span>';
  if (!s.enabled) return '<span class="status-badge info">停用</span>';
  if (s.balance!=null && !s.is_available) {
    return '<span class="status-badge error">余额不足</span>';
  }
  return '<span class="status-badge success">正常</span>';
}

function loadSkDetail(skId) {
  var sk = null;
  for (var i=0;i<skListCache.length;i++) {
    if (skListCache[i].id===skId) { sk = skListCache[i]; break; }
  }
  if (!sk) return;
  document.getElementById('skDetailName').textContent = esc(sk.name||sk.id);
  document.getElementById('skDetailBalance').textContent =
    sk.balance==null ? '--' : '￥'+Number(sk.balance).toFixed(2);
  document.getElementById('skDetailToday').textContent =
    '￥'+(sk.today_cost||0).toFixed(2);
  document.getElementById('skDetailMonth').textContent =
    '￥'+(sk.month_cost||0).toFixed(2);
  document.getElementById('skDetailTokens').textContent = K(sk.today_tokens||0);
  document.getElementById('skDetailRequests').textContent =
    String(sk.today_requests||0);
  document.getElementById('skDetailStatus').innerHTML = skStatusHtml(sk);
  api.get_sk_detail(skId).then(function(d){
    if (!d) return;
    var bal = d.balance || {};
    var text = '余额：';
    if (bal.balance!=null) {
      text += '￥'+Number(bal.balance).toFixed(2);
      if (bal.topped_up_balance!=null || bal.granted_balance!=null) {
        text += '（充值 ￥'+(bal.topped_up_balance||0).toFixed(2)+
                ' / 赠金 ￥'+(bal.granted_balance||0).toFixed(2)+'）';
      }
    } else {
      text += '--（等待首次余额轮询，约 10 分钟内；或点顶部刷新）';
    }
    document.getElementById('skBalanceDetail').textContent = text;
    renderSkModelBreakdown(d.model_today||[]);
    renderSkMonthTotals(d.model_month||[]);
    renderSkConversations(d.conversations||[]);
  });
  var weightSum = 0;
  for (var j=0;j<skListCache.length;j++) {
    weightSum += parseInt(skListCache[j].weight)||0;
  }
  var target = weightSum>0 ? Math.round(((parseInt(sk.weight)||0)/weightSum)*100) : 0;
  document.getElementById('skDetailMeta').textContent =
    '权重 '+sk.weight+'（目标约占 '+target+'%）| 上限 日￥'+(sk.daily_cost_cap||0)+
    ' / 月￥'+(sk.monthly_cost_cap||0)+
    (sk.time_windows&&sk.time_windows.length?' | 时段 '+sk.time_windows.join(';'):'')+
    ' | 费用按价格表估算，余额为实时查询';
  api.get_sk_daily_series(skId).then(function(series){ renderSkChart(series||[]); });
}

function renderSkModelBreakdown(models) {
  var h = '';
  if (!models.length) {
    h = '<div class="sk-hint">今日暂无网关用量记录——Codex 接入网关并产生对话后，这里会显示按模型的实时用量。</div>';
  }
  for (var i=0;i<models.length;i++) {
    var m = models[i];
    var label = modelLabel(m.model);
    var miss = Math.max((m.input_tokens||0)-(m.cached_tokens||0), 0);
    h += '<div class="model-card" style="margin-bottom:6px;">';
    h += '<div class="model-name-row"><span class="model-name-title">'+esc(label)+
         '</span><span class="status-badge info">￥'+Number(m.cost||0).toFixed(2)+'</span></div>';
    h += '<div class="model-grid">';
    h += '<div class="token-item"><div class="token-label">输入·缓存命中</div>'+
         '<div class="token-value">'+K(m.cached_tokens||0)+'</div></div>';
    h += '<div class="token-item"><div class="token-label">输入·缓存未命中</div>'+
         '<div class="token-value">'+K(miss)+'</div></div>';
    h += '</div><div class="model-full">';
    h += '<div class="token-item"><div class="token-label">输出 token</div>'+
         '<div class="token-value">'+K(m.output_tokens||0)+'</div></div>';
    h += '<div class="token-item"><div class="token-label">命中率</div><div class="token-value">'+
         '<span class="hit-badge '+(m.hit_rate>=80?'high':(m.hit_rate>=50?'mid':''))+'">'+
         (m.hit_rate||0)+'%</span></div></div>';
    h += '</div></div>';
  }
  document.getElementById('skModelBreakdown').innerHTML = h;
}

function renderSkMonthTotals(monthModels) {
  var h = '';
  for (var i=0;i<monthModels.length;i++) {
    var m = monthModels[i];
    var label = modelLabel(m.model);
    h += esc(label)+' ￥'+Number(m.cost||0).toFixed(2)+'（'+K(m.tokens_total||0)+
         ' token）';
    if (i < monthModels.length-1) h += '　';
  }
  if (!h) return;
  document.getElementById('skMonthTotals').textContent = '本月合计：' + h;
}

function renderSkConversations(convs) {
  var h = '';
  if (!convs || !convs.length) {
    h = '<div class="sk-hint">暂无对话记录——网关产生流量后显示。</div>';
  }
  for (var i=0;i<convs.length;i++) {
    var c = convs[i];
    h += '<div class="sk-row">';
    h += '<div class="sk-row-head"><span class="sk-name">'+esc(c.title||c.fingerprint)+
         '</span><span>￥'+Number(c.cost||0).toFixed(4)+'</span></div>';
    h += '<div class="sk-meta">'+K(c.tokens||0)+' token | '+c.requests+
         ' 次 | '+esc(c.last_seen||'')+'</div>';
    h += '</div>';
  }
  document.getElementById('skConvList').innerHTML = h;
}

function renderRecentConversations(convs) {
  var el = document.getElementById('recentConvList');
  if (!el) return;
  var h = '';
  if (!convs || !convs.length) {
    h = '<div class="sk-hint">暂无对话记录——网关产生流量后显示。</div>';
  }
  var items = (convs || []).slice(0, 8);
  for (var i=0;i<items.length;i++) {
    var c = items[i];
    h += '<div class="sk-row">';
    h += '<div class="sk-row-head"><span class="sk-name">'+esc(c.title||c.fingerprint)+
         '</span><span>￥'+Number(c.cost||0).toFixed(4)+'</span></div>';
    h += '<div class="sk-meta">SK '+esc(c.sk_id)+' | '+K(c.tokens||0)+
         ' token | '+c.requests+' 次 | '+esc(c.last_seen||'')+'</div>';
    h += '</div>';
  }
  el.innerHTML = h;
}

function ensureClearConvsButton() {
  if (document.getElementById('btnClearConvs')) return;
  var list = document.getElementById('recentConvList');
  if (!list || !list.closest) return;
  var card = list.closest('.card');
  if (!card) return;
  var header = card.querySelector('.card-header');
  if (!header) return;
  var btn = document.createElement('button');
  btn.type = 'button';
  btn.id = 'btnClearConvs';
  btn.className = 'conv-clear-btn';
  btn.textContent = '清空';
  btn.addEventListener('click', onClearConvsClick);
  header.appendChild(btn);
}

function resetClearConvsButton() {
  clearArmed = false;
  if (clearResetTimer) {
    clearTimeout(clearResetTimer);
    clearResetTimer = null;
  }
  var btn = document.getElementById('btnClearConvs');
  if (btn) {
    btn.classList.remove('armed');
    btn.textContent = '清空';
  }
}

function onClearConvsClick() {
  var btn = document.getElementById('btnClearConvs');
  if (!clearArmed) {
    clearArmed = true;
    if (btn) {
      btn.classList.add('armed');
      btn.textContent = '再点一次清空';
    }
    clearResetTimer = setTimeout(resetClearConvsButton, 3000);
    return;
  }
  resetClearConvsButton();
  api.clear_conversations().then(function() {
    refreshRecentConversations();
    if (btn) {
      btn.textContent = '已清空';
      setTimeout(function(){ if (btn) btn.textContent = '清空'; }, 2000);
    }
  }).catch(function() {
    resetClearConvsButton();
  });
}

function renderSkChart(series) {
  var cvs = document.getElementById('skChartCanvas');
  if (!cvs) return;
  if (window.__skChart) { window.__skChart.destroy(); window.__skChart = null; }
  var labels = series.map(function(d){return d.day;});
  var values = series.map(function(d){return d.cost;});
  window.__skChart = new Chart(cvs, {
    type: 'bar',
    data: {
      labels: labels,
      datasets: [{
        data: values,
        backgroundColor: values.map(function(v){
          return v>0.01 ? 'rgba(79,107,237,0.7)' : 'rgba(79,107,237,0.2)';
        }),
        borderColor: 'rgba(79,107,237,0.8)',
        borderWidth: 1,
        borderRadius: 4,
      }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: {display: false},
        tooltip: {
          backgroundColor: 'rgba(12,14,22,0.96)',
          titleColor: '#e4e8f0',
          bodyColor: '#b0b8cc',
          cornerRadius: 10,
          displayColors: false,
          callbacks: {label: function(ctx){return '￥'+ctx.raw.toFixed(4);}},
        },
      },
      scales: {
        x: {ticks: {color: '#6b6b80', font: {size: 10}}, grid: {display: false}, border: {display: false}},
        y: {
          ticks: {color: '#6b6b80', font: {size: 10}, callback: function(v){return '￥'+v;}},
          grid: {color: 'rgba(255,255,255,0.04)'},
          border: {display: false},
          beginAtZero: true,
        },
      },
    },
  });
}

function renderChart() {
  var cvs = document.getElementById('chartCanvas');
  if (!cvs) return;
  if (chart) { chart.destroy(); chart = null; }
  var full = window.__chartData || allChartData || [];
  var data;
  if (chartMode === 'week') {
    var today = new Date();
    var dow = today.getDay() || 7;
    var mon = new Date(today); mon.setDate(today.getDate() - dow + 1);
    var monStr = mon.toISOString().slice(5,10);
    var sun = new Date(mon); sun.setDate(mon.getDate() + 6);
    var sunStr = sun.toISOString().slice(5,10);
    data = full.filter(function(d){return d.date >= monStr && d.date <= sunStr});
  } else {
    data = full.slice();
  }
  var labels=[], values=[], modelData=[];
  for (var i=0;i<data.length;i++) { labels.push(data[i].date); values.push(data[i].cost); modelData.push(data[i].models||{}); }
  if (labels.length===0) {
    for (var k=6;k>=0;k--) { var dd=new Date(); dd.setDate(dd.getDate()-k); labels.push(('0'+(dd.getMonth()+1)).slice(-2)+'-'+('0'+dd.getDate()).slice(-2)); values.push(0); modelData.push({}); }
  }
  function pad(s,l){while(s.length<l)s+=' ';return s;}
  function modelLines(dayModels) {
    var longest = 0, mk;
    for (mk in dayModels) {
      if (!dayModels[mk]) continue;
      if (mk.length>longest) longest = mk.length;
    }
    var lines = [];
    for (mk in dayModels) {
      if (!dayModels[mk]) continue;
      lines.push(pad(mk+' ', longest+2)+'￥'+Number(dayModels[mk]).toFixed(4));
    }
    return lines;
  }
  var tickStep = Math.max(1, Math.ceil(data.length / 10));
  var showTicks = {};
  for (var ti=0; ti<data.length; ti+=tickStep) showTicks[ti] = true;
  showTicks[data.length-1] = true;
  chart = new Chart(cvs,{
    type:'bar',data:{labels:labels,datasets:[{data:values,backgroundColor:values.map(function(v){return v>0.5?'rgba(79,107,237,0.7)':'rgba(79,107,237,0.2)'}),borderColor:'rgba(79,107,237,0.8)',borderWidth:1,borderRadius:4,borderSkipped:false}]},
    options:{
      responsive:true,maintainAspectRatio:false,interaction:{mode:'index',intersect:false},
      plugins:{legend:{display:false},tooltip:{backgroundColor:'rgba(12,14,22,0.96)',titleColor:'#e4e8f0',bodyColor:'#b0b8cc',borderColor:'rgba(79,107,237,0.35)',borderWidth:1,cornerRadius:10,padding:14,titleFont:{size:14,weight:'600'},bodyFont:{size:12,family:'"Segoe UI","Microsoft YaHei",monospace'},displayColors:false,callbacks:{title:function(ctx){return ctx[0].label},label:function(ctx){return ['合计 ￥'+ctx.raw.toFixed(4)].concat(modelLines(modelData[ctx.dataIndex]||{}))}}}},
      scales:{x:{ticks:{color:'#6b6b80',font:{size:10},autoSkip:false,callback:function(v){return showTicks[v]?(data[v]?data[v].date:''):''}},grid:{display:false},border:{display:false}},y:{ticks:{color:'#6b6b80',font:{size:10},callback:function(v){return '￥'+v}},grid:{color:'rgba(255,255,255,0.04)'},border:{display:false},beginAtZero:true}},
    },
  });
}

function startTimer(min) {
  if(timer)clearInterval(timer);
  timer=setInterval(refreshData,(min||10)*60000);
}

// ===== Single timer for all effects =====
var effectTimer = null;

function stopEffects() {
  if (effectTimer) { clearInterval(effectTimer); effectTimer = null; }
  // Remove all effect elements from both panels
  var all = document.querySelectorAll('.petal,.matrix-drop');
  for (var i=0;i<all.length;i++) { if(all[i].parentNode) all[i].parentNode.removeChild(all[i]); }
}

function startEffects() {
  stopEffects();
  var theme = document.body.className.replace('theme-','');
  if (theme === 'geek') {
    var app = document.getElementById('mainPanel').querySelector('#app');
    if (!app) return;
    var pool = 'async await const let var function return import export default class extends new try catch throw if else for while switch case break continue this super static get set map filter reduce find some every push pop shift unshift slice splice sort reverse split join replace match test exec then catch finally resolve reject all race'.split(' ');
    function snip() { var len=3+Math.floor(Math.random()*6);var p=[];for(var i=0;i<len;i++)p.push(pool[Math.floor(Math.random()*pool.length)]);return p.join(' ')+(Math.random()>0.5?'();':' {'); }
    function add() {
      var d = document.createElement('div'); d.className = 'matrix-drop';
      d.textContent = snip(); d.style.left = (2+Math.random()*86)+'%';
      d.style.animationDuration = (10+Math.random()*14)+'s';
      app.appendChild(d);
      setTimeout(function(){if(d.parentNode)d.remove()}, 26000);
    }
    for (var i=0;i<8;i++) { setTimeout(function(){add()}, i*600); }
    effectTimer = setInterval(add, 1500+Math.random()*2500);
  }
  if (theme === 'cute') {
    var app2 = document.getElementById('mainPanel').querySelector('#app');
    if (!app2) return;
    var colors = ['#e8849a','#f08ca8','#e8708a','#f598b0','#e87890','#f4849e'];
    function addPetal() {
      var p = document.createElement('div'); p.className = 'petal';
      var size = 5+Math.random()*8;
      p.style.cssText = 'width:'+size+'px;height:'+size+'px;background:'+colors[Math.floor(Math.random()*colors.length)]+';border-radius:50% 0 50% 0;left:'+Math.random()*92+'%;animation-duration:'+(7+Math.random()*10)+'s;animation-delay:0s';
      app2.appendChild(p);
      setTimeout(function(){if(p.parentNode)p.remove()}, 18000);
    }
    for (var i=0;i<12;i++) { setTimeout(function(){addPetal()}, i*400+Math.random()*600); }
    effectTimer = setInterval(addPetal, 1200+Math.random()*1500);
  }
}

// ===== Drag =====
var drag = {active:false,sx:0,sy:0,wx:0,wy:0,init:false};
document.addEventListener('mousedown',function(e){
  if(!e.target.closest('.titlebar'))return;
  if(e.target.closest('button')||e.target.closest('.titlebar-actions'))return;
  if(!drag.init){api.get_window_pos().then(function(p){if(p){drag.wx=p.x;drag.wy=p.y;drag.init=true}})}
  drag.active=true;drag.sx=e.screenX;drag.sy=e.screenY;e.preventDefault();
});
document.addEventListener('mousemove',function(e){
  if(!drag.active)return;
  var dx=e.screenX-drag.sx,dy=e.screenY-drag.sy;
  drag.sx=e.screenX;drag.sy=e.screenY;drag.wx+=dx;drag.wy+=dy;
  api.move_to(drag.wx,drag.wy);
});
document.addEventListener('mouseup',function(){drag.active=false});

// ===== Chart toggle =====
document.querySelectorAll('.ctg').forEach(function(el){
  el.addEventListener('click',function(){
    document.querySelectorAll('.ctg').forEach(function(b){b.classList.remove('active')});
    this.classList.add('active');
    chartMode = this.dataset.mode;
    document.getElementById('chartTitle').textContent = chartMode==='month'?'本月用量':'近七天用量';
    renderChart();
  });
});

// ===== Theme =====
function setTheme(name) {
  document.body.className = 'theme-'+name;
  document.querySelectorAll('.theme-opt').forEach(function(el){el.classList.toggle('active',el.dataset.theme===name)});
  startEffects();
}
window.setTheme = setTheme;

// ===== Buttons =====
function manualRefresh() {
  refreshData();
}
window.manualRefresh = manualRefresh;
document.getElementById('btnRefresh').addEventListener('click',manualRefresh);
document.getElementById('btnSettings').addEventListener('click',function(){showPanel('settings')});
document.getElementById('btnClose').addEventListener('click',function(){api.hide_window()});
document.querySelectorAll('.theme-opt').forEach(function(el){el.addEventListener('click',function(){setTheme(this.dataset.theme)})});

// ===== SK Management =====
var SK_MASK = '********';
var editingSkId = null;
var skPoolCache = [];

function esc(s) {
  return String(s==null?'':s)
    .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')
    .replace(/"/g,'&quot;');
}

function showSkStatus(msg, type) {
  document.getElementById('skStatus').innerHTML =
    '<span class="status-badge '+type+'">'+msg+'</span>';
}

function loadSkPanel() {
  loadGatewayStatus();
  loadSkList();
  loadGlobalForm();
  loadConversations();
  loadEvents();
  loadSyncForm();
  loadDevEnvironment();
}

function loadGatewayStatus() {
  api.get_gateway_status().then(function(s){
    if(!s) return;
    var cx = s.codex || {};
    var hint = document.getElementById('codexStatus');
    if (!cx.exists) {
      hint.innerHTML = '<span class="status-badge error">未找到 Codex 配置</span>';
    } else if (cx.mode === 'gateway') {
      hint.innerHTML = '<span class="status-badge success">已接入网关</span> base_url: '+esc(cx.base_url)
        + (cx.backup ? '<br>备份: '+esc(cx.backup) : '');
    } else {
      hint.innerHTML = '<span class="status-badge info">当前直连</span> base_url: '+esc(cx.base_url||'');
    }
    document.getElementById('gatewayStatus').innerHTML =
      '运行: ' + (s.running
        ? '<span class="status-badge success">运行中</span>'
        : '<span class="status-badge error">未启动</span>')
      + ' 端口: ' + esc(s.port||s.gateway_port||'-')
      + ' 单对话阈值: ￥' + esc(s.conversation_cost_limit||0);
  });
}

function loadSkList() {
  api.get_sk_pool().then(function(list){
    skPoolCache = list||[];
    var h = '';
    if (!skPoolCache.length) h = '<div class="sk-hint">尚未添加 SK。</div>';
    for (var i=0;i<skPoolCache.length;i++) {
      var s = skPoolCache[i];
      var status = skStatusHtml(s);
      h += '<div class="sk-row">';
      h += '<div class="sk-row-head"><span class="sk-name">'+esc(s.name||s.id)+'</span><span>'+
           (s.is_default?'<span class="status-badge info">默认</span>':'')+
           (s.is_platform?'<span class="status-badge info">主</span>':'')+
           status+'</span></div>';
      h += '<div class="sk-meta">权重 '+esc(s.weight)+' | 今日 ￥'+(s.today_cost||0).toFixed(2)+
           ' | 余额 '+(s.balance==null?'--':'￥'+Number(s.balance).toFixed(2))+'</div>';
      h += '<div class="sk-meta">上游 '+esc(s.base_url||'全局默认')+
           (s.balance_path&&s.balance_path!=='/user/balance'
             ?' | 余额路径 '+esc(s.balance_path):'')+'</div>';
      h += '<div class="sk-meta">上限 日￥'+(s.daily_cost_cap||0)+' / 月￥'+(s.monthly_cost_cap||0)+
           (s.time_windows&&s.time_windows.length?' | 时段 '+esc(s.time_windows.join(';')):'')+'</div>';
      h += '<div class="sk-actions">';
      h += '<button class="btn btn-secondary btn-sm" onclick="editSk(\''+esc(s.id)+'\')">编辑</button>';
      h += '<button class="btn btn-secondary btn-sm" onclick="toggleSk(\''+esc(s.id)+'\')">'+
           (s.enabled?'停用':'启用')+'</button>';
      h += '<button class="btn btn-secondary btn-sm" id="del-'+esc(s.id)+'" '+
           'onclick="deleteSk(\''+esc(s.id)+'\')">删除</button>';
      h += '</div></div>';
    }
    document.getElementById('skList').innerHTML = h;
  });
}

function toggleSk(id) {
  for (var i=0;i<skPoolCache.length;i++) {
    if (skPoolCache[i].id===id) { skPoolCache[i].enabled = !skPoolCache[i].enabled; break; }
  }
  api.save_sk_pool(JSON.stringify(skPoolCache)).then(function(){
    loadSkList();
    renderSkTabs();
  });
}
window.toggleSk = toggleSk;

function deleteSk(id) {
  var btn = document.getElementById('del-'+id);
  if (!btn || btn.dataset.confirm !== '1') {
    if (btn) {
      btn.dataset.confirm = '1';
      btn.textContent = '确认删除';
    }
    setTimeout(function(){
      if (btn) { btn.dataset.confirm = '0'; btn.textContent = '删除'; }
    }, 3000);
    return;
  }
  var remaining = [];
  for (var i=0;i<skPoolCache.length;i++) {
    if (skPoolCache[i].id !== id) remaining.push(skPoolCache[i]);
  }
  api.save_sk_pool(JSON.stringify(remaining)).then(function(){
    showSkStatus('已删除 '+id,'success');
    if (activeSkId === id) activeSkId = null;
    loadSkList();
    renderSkTabs();
  });
}
window.deleteSk = deleteSk;

function editSk(id) {
  var s = null;
  for (var i=0;i<skPoolCache.length;i++) {
    if (skPoolCache[i].id===id) { s = skPoolCache[i]; break; }
  }
  if (!s) return;
  editingSkId = id;
  document.getElementById('skFormTitle').textContent = '编辑 SK：'+s.name;
  document.getElementById('skName').value = s.name||'';
  document.getElementById('skApiKey').value = s.api_key||'';
  document.getElementById('skBaseUrl').value = s.base_url||'';
  document.getElementById('skBalancePath').value = s.balance_path||'';
  document.getElementById('skWeight').value = s.weight||1;
  document.getElementById('skDailyCap').value = s.daily_cost_cap||'';
  document.getElementById('skMonthlyCap').value = s.monthly_cost_cap||'';
  document.getElementById('skWindows').value = (s.time_windows||[]).join('; ');
  document.getElementById('skDefault').checked = !!s.is_default;
  document.getElementById('skPlatform').checked = !!s.is_platform;
  document.getElementById('skEnabled').checked = s.enabled!==false;
  document.getElementById('skFormCard').style.display = 'block';
}
window.editSk = editSk;

function addSk() {
  editingSkId = null;
  document.getElementById('skFormTitle').textContent = '新增 SK';
  ['skName','skApiKey','skDailyCap','skMonthlyCap','skWindows','skBaseUrl','skBalancePath'].forEach(function(id){
    document.getElementById(id).value = '';
  });
  document.getElementById('skWeight').value = 1;
  document.getElementById('skDefault').checked = false;
  document.getElementById('skPlatform').checked = false;
  document.getElementById('skEnabled').checked = true;
  document.getElementById('skFormCard').style.display = 'block';
}

function saveSk() {
  var name = document.getElementById('skName').value.trim();
  var rawKey = document.getElementById('skApiKey').value.trim();
  if (!name) { showSkStatus('请填写名称','error'); return; }
  var entry = {
    id: editingSkId || ('sk-' + Date.now().toString(36)),
    name: name,
    api_key: rawKey,
    weight: parseInt(document.getElementById('skWeight').value)||1,
    daily_cost_cap: parseFloat(document.getElementById('skDailyCap').value)||0,
    monthly_cost_cap: parseFloat(document.getElementById('skMonthlyCap').value)||0,
    time_windows: document.getElementById('skWindows').value
      .split(';').map(function(t){return t.trim();}).filter(Boolean),
    is_default: document.getElementById('skDefault').checked,
    is_platform: document.getElementById('skPlatform').checked,
    enabled: document.getElementById('skEnabled').checked,
    base_url: document.getElementById('skBaseUrl').value.trim(),
    balance_path: document.getElementById('skBalancePath').value.trim(),
  };
  if (editingSkId) {
    for (var i=0;i<skPoolCache.length;i++) {
      if (skPoolCache[i].id===editingSkId) {
        if (!rawKey || rawKey===SK_MASK) entry.api_key = skPoolCache[i].api_key;
        skPoolCache[i] = entry;
        break;
      }
    }
  } else {
    skPoolCache.push(entry);
  }
  api.save_sk_pool(JSON.stringify(skPoolCache)).then(function(r){
    if (r && r.success===false) {
      showSkStatus(r.error||'保存失败','error');
      loadSkList();
      return;
    }
    showSkStatus('已保存','success');
    document.getElementById('skFormCard').style.display = 'none';
    loadSkList();
    renderSkTabs();
  });
}

function loadGlobalForm() {
  api.get_gateway_status().then(function(s){
    if (!s) return;
    document.getElementById('gwPort').value = s.gateway_port||8787;
    document.getElementById('convLimit').value = s.conversation_cost_limit||5;
    document.getElementById('balancePoll').value = s.balance_poll_minutes||10;
    document.getElementById('upstreamBase').value = s.upstream_base_url||'';
    document.getElementById('balancePath').value = s.balance_path||'';
    document.getElementById('platformBase').value = s.platform_base_url||'';
    document.getElementById('providerName').value = s.provider_name||'deepseek';
    priceTable = s.price_table || {};
    if (!priceTable._peak) priceTable._peak = {};
    document.getElementById('peakWindows').value =
      (priceTable._peak_windows||['09:00-12:00','14:00-18:00']).join('; ');
    ensureModelNames(function(){
      buildPriceModelOptions();
      loadPriceForm();
    });
  });
}

// ===== Per-model price table =====
var priceTable = {};
var PRICE_MODEL_DEFAULT = 'default';

function priceModelKey() {
  var sel = document.getElementById('priceModel');
  return (sel && sel.value) ? sel.value : PRICE_MODEL_DEFAULT;
}

function buildPriceModelOptions() {
  var sel = document.getElementById('priceModel');
  if (!sel) return;
  var h = '';
  for (var i=0;i<allModelNames.length;i++) {
    h += '<option value="'+esc(allModelNames[i])+'">'+esc(allModelNames[i])+'</option>';
  }
  h += '<option value="'+PRICE_MODEL_DEFAULT+'">其他模型（默认价）</option>';
  sel.innerHTML = h;
  sel.addEventListener('change', function(){ loadPriceForm(); });
}

function readPriceInputs() {
  return {
    off: {
      cache_hit: parseFloat(document.getElementById('priceHit').value)||0,
      cache_miss: parseFloat(document.getElementById('priceMiss').value)||0,
      output: parseFloat(document.getElementById('priceOut').value)||0,
    },
    peak: {
      cache_hit: parseFloat(document.getElementById('peakHit').value)||0,
      cache_miss: parseFloat(document.getElementById('peakMiss').value)||0,
      output: parseFloat(document.getElementById('peakOut').value)||0,
    },
  };
}

function commitPriceForm() {
  var prices = readPriceInputs();
  var key = priceModelKey();
  priceTable[key] = prices.off;
  if (!priceTable._peak) priceTable._peak = {};
  priceTable._peak[key] = prices.peak;
}

function loadPriceForm() {
  var key = priceModelKey();
  var fallback = priceTable[PRICE_MODEL_DEFAULT] || {};
  var peakFallback = (priceTable._peak||{})[PRICE_MODEL_DEFAULT] || {};
  var off = priceTable[key] || fallback;
  var peak = (priceTable._peak||{})[key] || peakFallback;
  document.getElementById('priceHit').value = off.cache_hit!=null?off.cache_hit:0;
  document.getElementById('priceMiss').value = off.cache_miss!=null?off.cache_miss:0;
  document.getElementById('priceOut').value = off.output!=null?off.output:0;
  document.getElementById('peakHit').value = peak.cache_hit!=null?peak.cache_hit:0;
  document.getElementById('peakMiss').value = peak.cache_miss!=null?peak.cache_miss:0;
  document.getElementById('peakOut').value = peak.output!=null?peak.output:0;
  document.getElementById('priceHint').textContent = key===PRICE_MODEL_DEFAULT
    ? '当前编辑：未单独配置的模型（默认价）'
    : '当前编辑：'+key+(priceTable[key]?'':'（沿用默认价，保存后单独生效）');
}

function saveGlobal() {
  commitPriceForm();
  var windows = document.getElementById('peakWindows').value
    .split(';').map(function(t){return t.trim();}).filter(Boolean);
  priceTable._peak_windows = windows;
  if (!priceTable._peak_weekdays) priceTable._peak_weekdays = [0, 1, 2, 3, 4];
  var data = {
    gateway_port: parseInt(document.getElementById('gwPort').value)||8787,
    conversation_cost_limit: parseFloat(document.getElementById('convLimit').value)||5,
    balance_poll_minutes: parseInt(document.getElementById('balancePoll').value)||10,
    upstream_base_url: document.getElementById('upstreamBase').value.trim(),
    balance_path: document.getElementById('balancePath').value.trim()||'/user/balance',
    platform_base_url: document.getElementById('platformBase').value.trim(),
    codex_provider_name: document.getElementById('providerName').value.trim()||'deepseek',
    price_table: priceTable,
  };
  api.save_settings(JSON.stringify(data)).then(function(r){
    if (r && r.success===false) {
      showSkStatus(r.error||'保存失败','error');
      return;
    }
    api.reload_gateway_config().then(function(){
      showSkStatus('全局配置已保存并生效','success');
      loadGatewayStatus();
      loadSkList();
    });
  });
}

function applyGateway() {
  api.apply_codex_gateway().then(function(st){
    loadGatewayStatus();
    showSkStatus('已写入 Codex 配置，请重启一次 Codex 生效（之后切换 SK 无需重启）','success');
  });
}

function restoreGateway() {
  api.restore_codex_config().then(function(r){
    loadGatewayStatus();
    showSkStatus(r&&r.restored ? '已还原直连，重启 Codex 生效' : '未找到备份，无法还原','info');
  });
}

function loadConversations() {
  api.get_conversations().then(function(list){
    var h = '';
    if (!list || !list.length) h = '<div class="sk-hint">暂无对话记录</div>';
    for (var i=0;i<list.length;i++) {
      var c = list[i];
      h += '<div class="sk-row">';
      h += '<div class="sk-row-head"><span class="sk-name">'+esc(c.title||c.fingerprint)+'</span>'+
           '<span class="status-badge info">'+esc(c.sk_id)+'</span></div>';
      h += '<div class="sk-meta">￥'+Number(c.cost||0).toFixed(4)+' | '+K(c.tokens||0)+
           ' token | '+c.requests+' 次 | '+esc(c.last_seen||'')+'</div>';
      h += '</div>';
    }
    document.getElementById('convList').innerHTML = h;
  });
}

function loadEvents() {
  api.get_events(50).then(function(list){
    var h = '';
    if (!list || !list.length) h = '<div class="sk-hint">暂无事件</div>';
    for (var i=0;i<list.length;i++) {
      var e = list[i];
      var tone = e.kind==='server_error' ? 'error'
        : (e.kind==='key_switched' ? 'info' : 'success');
      h += '<div class="sk-row">';
      h += '<div class="sk-row-head"><span class="status-badge '+tone+'">'+esc(e.kind)+'</span>'+
           '<span>'+esc(e.ts||'')+'</span></div>';
      h += '<div class="sk-meta">'+(e.sk_id?'SK '+esc(e.sk_id)+' | ':'')+esc(e.message)+'</div>';
      h += '</div>';
    }
    document.getElementById('eventList').innerHTML = h;
  });
}

// ===== Codex sync (cloud folder) =====
function renderSyncStatus(st, extra) {
  var box = document.getElementById('syncStatusBox');
  if (!st) { box.textContent = '--'; return; }
  var h = '';
  h += st.exists
    ? '<span class="status-badge success">目录就绪</span>'
    : '<span class="status-badge error">目录不可用</span>';
  h += ' 远端 '+Number(st.files||0)+' 个文件 | 本机 '+Number(st.local_files||0)+
       ' 个 | 冲突 '+Number(st.conflicts||0);
  var db = st.db_counts || {}, metaRows = 0;
  for (var k in db) metaRows += Number(db[k]||0);
  h += ' | 元数据 '+metaRows+' 行';
  if (st.memories !== undefined) h += ' | 记忆 '+Number(st.memories||0)+' 条';
  if (st.last_sync) h += ' | 上次同步 '+esc(st.last_sync);
  if (st.codex_home) h += '<br>本机 Codex 目录：'+esc(st.codex_home);
  if (extra) h += '<br>'+extra;
  box.innerHTML = h;
}

function loadSyncForm() {
  api.get_codex_sync_status().then(function(st){
    if (!st) return;
    T('toggleSyncEnabled', !!st.enabled);
    T('toggleSyncAuto', st.auto!==false);
    document.getElementById('syncDir').value = st.dir||'';
    document.getElementById('syncInterval').value = st.interval||15;
    renderSyncStatus(st);
  }).catch(function(){});
}

function saveSyncSettings() {
  var payload = {
    codex_sync_enabled: O('toggleSyncEnabled'),
    codex_sync_auto: O('toggleSyncAuto'),
    codex_sync_interval_minutes: parseInt(document.getElementById('syncInterval').value)||15,
    codex_sync_dir: document.getElementById('syncDir').value.trim(),
  };
  api.save_codex_sync_settings(JSON.stringify(payload)).then(function(r){
    if (r && r.warning) {
      showSkStatus(r.warning, 'error');
    } else {
      showSkStatus('同步设置已保存', 'success');
    }
    loadSyncForm();
  }).catch(function(){
    showSkStatus('同步设置保存失败', 'error');
  });
}

function runSync(mode) {
  var label = mode==='push' ? '上传' : (mode==='pull' ? '下载' : '双向同步');
  showSkStatus(label+'中...', 'info');
  api.run_codex_sync(mode).then(function(r){
    if (!r || r.error) {
      showSkStatus((r&&r.error)||'同步失败', 'error');
      loadSyncForm();
      return;
    }
    var text = '上传 '+Number(r.pushed||0)+' / 下载 '+Number(r.pulled||0)+
               ' / 合并 '+Number(r.merged||0)+' / 删除 '+Number(r.removed||0)+
               ' / 冲突 '+((r.conflicts||[]).length);
    var db = r.db || {}, dbImport = 0, dbPush = 0;
    for (var k in db) {
      if (db[k] && !db[k].error) {
        dbImport += Number(db[k].imported||0);
        dbPush += Number(db[k].pushed||0);
      }
    }
    if (dbImport || dbPush) {
      text += ' / 元数据 导入 '+dbImport+' 推送 '+dbPush;
    }
    if ((r.errors||[]).length) text += ' / 错误 '+(r.errors||[]).length;
    showSkStatus(label+'完成：'+text, (r.conflicts||[]).length?'info':'success');
    renderSyncStatus(r.status, text);
    loadGatewayStatus();
    loadSkList();
  }).catch(function(){
    showSkStatus('同步调用失败', 'error');
  });
}

function chooseSyncDir() {
  api.choose_codex_sync_dir().then(function(r){
    if (r && r.path) {
      document.getElementById('syncDir').value = r.path;
      showSkStatus('已选择目录，记得保存同步设置', 'info');
    }
  }).catch(function(){});
}

function openSyncDir() {
  api.open_codex_sync_dir().then(function(r){
    if (!r || !r.opened) showSkStatus('目录不存在或无法打开', 'error');
  }).catch(function(){});
}

// ===== Manual next-conversation SK =====
function saveManualNextSk() {
  var select = document.getElementById('manualNextSk');
  if (!select) return;
  api.set_manual_next_sk(select.value).then(function(result){
    if (!result || result.success === false) {
      showSkStatus((result&&result.error)||'切换 SK 失败', 'error');
      return;
    }
    showSkStatus(
      select.value ? '已指定新对话 SK，仅影响后续新对话' : '已恢复自动调度',
      'success');
    loadSkList();
  }).catch(function(){
    showSkStatus('切换 SK 失败', 'error');
  });
}

// ===== Development environment =====
var devWorkspacePaths = [];
var devMappings = [];
var devMappingStatuses = {};
var devMappingEditingId = null;

function renderDevWorkspaces() {
  var box = document.getElementById('devWorkspaceList');
  if (!box) return;
  box.innerHTML = '';
  if (!devWorkspacePaths.length) {
    var empty = document.createElement('div');
    empty.className = 'dev-workspace-empty';
    empty.textContent = '尚未配置工作区';
    box.appendChild(empty);
    return;
  }
  devWorkspacePaths.forEach(function(path){
    var row = document.createElement('div');
    row.className = 'dev-workspace-item';
    var label = document.createElement('span');
    label.className = 'dev-workspace-path';
    label.textContent = path;
    label.title = path;
    var remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'dev-workspace-remove';
    remove.textContent = '移除';
    remove.addEventListener('click', function(){
      devWorkspacePaths = devWorkspacePaths.filter(function(value){
        return value !== path;
      });
      renderDevWorkspaces();
      saveDevWorkspaces();
    });
    row.appendChild(label);
    row.appendChild(remove);
    box.appendChild(row);
  });
  renderDevMappings();
}

function saveDevWorkspaces() {
  api.save_settings(JSON.stringify({
    dev_vscode_workspaces: devWorkspacePaths.slice()
  })).then(function(result){
    if (result && result.success === false) {
      showSkStatus(result.error||'保存 VS Code 工作区失败','error');
      return;
    }
    showSkStatus('VS Code 工作区配置已保存','success');
  }).catch(function(){
    showSkStatus('保存 VS Code 工作区失败','error');
  });
}

function addDevWorkspaces(kind) {
  api.choose_dev_workspaces(kind).then(function(result){
    if (result && result.error) {
      showSkStatus(result.error,'error');
      return;
    }
    var selected = (result&&result.paths)||[];
    var existing = {};
    devWorkspacePaths.forEach(function(path){
      existing[path.toLowerCase()] = true;
    });
    selected.forEach(function(path){
      if (!existing[path.toLowerCase()]) {
        devWorkspacePaths.push(path);
        existing[path.toLowerCase()] = true;
      }
    });
    renderDevWorkspaces();
    if (selected.length) saveDevWorkspaces();
  }).catch(function(){
    showSkStatus('选择 VS Code 工作区失败','error');
  });
}

function mappingStatusLabel(item) {
  var state = devMappingStatuses[item.id] || {};
  var status = state.status || 'unknown';
  var labels = {
    mounted: ['已挂载', 'success'],
    mounted_no_baseline: ['已挂载 / 无基线', 'info'],
    unmounted: ['未挂载', 'success'],
    recoverable: ['可恢复', 'info'],
    missing_source: ['无本地目录', 'info'],
    conflict: ['状态冲突', 'error'],
    wrong_target: ['链接目标错误', 'error'],
    wrong_volume: ['盘符错误', 'error'],
    configured: ['已配置', 'success'],
    source_missing: ['本地目录缺失', 'error'],
    git_permission: ['Git 权限异常', 'error'],
    unknown: ['待检查', 'info']
  };
  return labels[status] || [status, 'info'];
}

function renderDevMappings() {
  var box = document.getElementById('devMappingList');
  if (!box) return;
  box.innerHTML = '';
  if (!devMappings.length) {
    var empty = document.createElement('div');
    empty.className = 'dev-workspace-empty';
    empty.textContent = '尚未配置路径映射';
    box.appendChild(empty);
    return;
  }
  devMappings.forEach(function(item){
    var row = document.createElement('div');
    row.className = 'dev-mapping-item';
    var status = mappingStatusLabel(item);
    var head = document.createElement('div');
    head.className = 'dev-mapping-head';
    var badge = document.createElement('span');
    badge.className = 'status-badge ' + status[1];
    badge.textContent = status[0];
    var name = document.createElement('strong');
    name.textContent = item.name;
    var strategy = document.createElement('span');
    strategy.className = 'dev-mapping-strategy';
    strategy.textContent = item.strategy === 'git_sync' ? 'Git 同步' : '链接';
    var actions = document.createElement('span');
    actions.className = 'dev-mapping-actions';
    var edit = document.createElement('button');
    edit.type = 'button';
    edit.className = 'btn btn-secondary btn-sm';
    edit.textContent = '编辑';
    edit.addEventListener('click', function(){ openDevMappingEditor(item.id); });
    var remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'dev-workspace-remove';
    remove.textContent = '移除';
    remove.addEventListener('click', function(){ removeDevMapping(item.id); });
    actions.appendChild(edit);
    actions.appendChild(remove);
    head.appendChild(badge);
    head.appendChild(name);
    head.appendChild(strategy);
    head.appendChild(actions);
    var paths = document.createElement('div');
    paths.className = 'dev-mapping-paths';
    var state = devMappingStatuses[item.id] || {};
    var sourceText = item.source_mode === 'vscode_workspaces'
      ? '自动读取 VS Code 工作区中的 .vscode'
      : (state.source || item.source || '');
    paths.textContent = sourceText + '  ↔  ' +
      (state.target || item.target || '');
    row.appendChild(head);
    row.appendChild(paths);
    if (item.source_mode === 'vscode_workspaces') {
      var detail = document.createElement('div');
      detail.className = 'dev-mapping-detail';
      detail.textContent = devWorkspacePaths.length
        ? '已记录 ' + devWorkspacePaths.length + ' 个工作区'
        : '尚未记录工作区';
      row.appendChild(detail);
    }
    box.appendChild(row);
  });
}

function saveDevMappings(nextMappings) {
  api.save_settings(JSON.stringify({
    dev_mappings: nextMappings
  })).then(function(result){
    if (result && result.success === false) {
      showSkStatus(result.error||'保存路径映射失败','error');
      return;
    }
    devMappings = nextMappings.slice();
    renderDevMappings();
    showSkStatus('路径映射已保存','success');
    validateDevEnvironment();
  }).catch(function(){
    showSkStatus('保存路径映射失败','error');
  });
}

function openDevMappingEditor(mappingId) {
  var item = null;
  for (var i=0;i<devMappings.length;i++) {
    if (devMappings[i].id === mappingId) {
      item = devMappings[i];
      break;
    }
  }
  if (!item) {
    var uid = 'mapping-' + Date.now().toString(36);
    item = {
      id: uid,
      name: '',
      source: '',
      target: '',
      strategy: 'junction',
      mount_mode: 'switch',
      enabled: true
    };
  }
  devMappingEditingId = item.id;
  document.getElementById('devMappingTitle').textContent =
    mappingId ? '编辑路径映射' : '添加路径映射';
  document.getElementById('devMappingName').value = item.name || '';
  document.getElementById('devMappingStrategy').value =
    item.strategy || 'junction';
  document.getElementById('devMappingSource').value =
    item.source_mode === 'vscode_workspaces' ? '' : (item.source || '');
  document.getElementById('devMappingSource').disabled =
    item.source_mode === 'vscode_workspaces';
  document.getElementById('devMappingTarget').value = item.target || '';
  document.getElementById('devMappingEnabled').checked =
    item.enabled !== false;
  document.getElementById('devMappingOverlay').hidden = false;
}

function closeDevMappingEditor() {
  document.getElementById('devMappingOverlay').hidden = true;
  devMappingEditingId = null;
}

function chooseDevMappingPath(targetId) {
  api.choose_dev_workspaces('folder').then(function(result){
    var path = ((result&&result.paths)||[])[0];
    if (path) document.getElementById(targetId).value = path;
  }).catch(function(){
    showSkStatus('选择目录失败','error');
  });
}

function saveDevMappingEditor() {
  var mappingId = devMappingEditingId;
  if (!mappingId) return;
  var existing = null;
  for (var i=0;i<devMappings.length;i++) {
    if (devMappings[i].id === mappingId) existing = devMappings[i];
  }
  var sourceMode = existing && existing.source_mode;
  var item = {
    id: mappingId,
    name: document.getElementById('devMappingName').value.trim(),
    target: document.getElementById('devMappingTarget').value.trim(),
    strategy: document.getElementById('devMappingStrategy').value,
    enabled: document.getElementById('devMappingEnabled').checked
  };
  if (sourceMode === 'vscode_workspaces') {
    item.source_mode = sourceMode;
  } else {
    item.source = document.getElementById('devMappingSource').value.trim();
  }
  if (item.strategy === 'junction') item.mount_mode = 'switch';
  var next = [];
  var replaced = false;
  devMappings.forEach(function(current){
    if (current.id === mappingId) {
      next.push(item);
      replaced = true;
    } else {
      next.push(current);
    }
  });
  if (!replaced) next.push(item);
  closeDevMappingEditor();
  saveDevMappings(next);
}

function removeDevMapping(mappingId) {
  var next = devMappings.filter(function(item){
    return item.id !== mappingId;
  });
  saveDevMappings(next);
}

function renderDevValidation(result) {
  var box = document.getElementById('devPathStatus');
  if (!box) return;
  if (!result || !result.checks) {
    box.textContent = '路径检测失败';
    return;
  }
  devMappingStatuses = {};
  var pending = 0;
  result.checks.forEach(function(item){
    devMappingStatuses[item.id] = item;
    if (item.path_required ||
        item.status === 'conflict' ||
        item.status === 'wrong_target' ||
        item.status === 'wrong_volume' ||
        item.status === 'source_missing' ||
        item.status === 'git_permission') {
      pending += 1;
    }
  });
  renderDevMappings();
  var summary = document.getElementById('devMappingSummary');
  if (summary) {
    summary.textContent = result.checks.length + ' 项映射 · ' +
      (result.ok ? '全部正常' : pending + ' 项需要处理');
  }
  box.innerHTML = result.ok
    ? '<span class="status-badge success">正常</span> 映射检查通过'
    : '<span class="status-badge error">待处理</span> 请检查标记异常的映射';
  var ssh = result.settings && result.settings.ssh_keys;
  if (ssh && !ssh.available) {
    box.innerHTML += '<div><span class="status-badge info">SSH</span> ' +
      '当前用户目录未发现私钥</div>';
  }
}

function loadDevEnvironment() {
  var input = document.getElementById('devPortableRoot');
  if (!input) return;
  api.get_settings().then(function(settings){
    input.value = (settings&&settings.dev_portable_root)||'';
    var configured = (settings&&settings.dev_vscode_workspaces)||[];
    if (typeof configured === 'string') configured = [configured];
    devWorkspacePaths = configured.slice();
    renderDevWorkspaces();
    var mappings = (settings&&settings.dev_mappings)||[];
    if (!Array.isArray(mappings)) mappings = [];
    devMappings = mappings.slice();
    renderDevMappings();
  });
  api.validate_dev_paths().then(function(result){
    renderDevValidation(result);
    var op = document.getElementById('devOperationStatus');
    if (op && result && result.settings) {
      document.getElementById('devPortableRoot').value =
        result.settings.portable_root || '';
    }
  }).catch(function(){
    renderDevValidation(null);
  });
}

function showDevOperation(result) {
  var box = document.getElementById('devOperationStatus');
  if (!box) return;
  if (result && result.status === 'blocked') {
    var blocks = (result.blocking||[]);
    if (!blocks.length && result.link_result) {
      blocks = result.link_result.blocking || [];
    }
    var detail = blocks.map(function(item){
      return esc(item.name||'未知进程') + '  PID ' + item.pid +
        (item.path ? '\n' + item.path : '');
    }).join('\n');
    box.innerHTML = '<span class="status-badge error">目录被占用</span> ' +
      esc(result.error||result.message||'无法释放目录') +
      (detail ? '<pre class="dev-blocking-detail">'+esc(detail)+'</pre>' : '');
    return;
  }
  if (result && result.status === 'path_required') {
    var missing = (result.path_required||[])[0] || {};
    box.innerHTML = '<span class="status-badge error">路径无效</span> '+
      esc(missing.message||'请选择正确的开发盘目录');
    chooseDevRoot(true);
    return;
  }
  if (result && result.status === 'target_not_empty') {
    box.innerHTML = '<span class="status-badge info">需要确认</span> '+
      esc(result.message||'E 盘目标目录已有文件');
    return;
  }
  if (result && result.status === 'git_check_failed') {
    box.innerHTML = '<span class="status-badge error">检查失败</span> '+
      esc(result.error||'无法检查所有 Git 仓库，未关闭任何程序');
    return;
  }
  if (result && result.status === 'setup_required') {
    box.innerHTML = '<span class="status-badge info">需要初始化</span> '+
      '请先确认首次迁移或修复链接';
    renderDevValidation({checks:(result.actions_required||[])});
    return;
  }
  var ok = result && result.success !== false && result.status !== 'failed';
  box.innerHTML = '<span class="status-badge '+(ok?'success':'error')+'">'+
    (ok?'完成':'失败')+'</span> '+
    esc((result&&(result.message||result.error))||'');
  loadDevEnvironment();
}

var appConfirmResolve = null;

function closeAppConfirm(accepted) {
  var overlay = document.getElementById('appConfirmOverlay');
  if (overlay) overlay.hidden = true;
  var resolve = appConfirmResolve;
  appConfirmResolve = null;
  if (resolve) resolve(accepted);
}

function showAppConfirm(title, message) {
  return new Promise(function(resolve) {
    if (appConfirmResolve) appConfirmResolve(false);
    appConfirmResolve = resolve;
    document.getElementById('appConfirmTitle').textContent = title;
    document.getElementById('appConfirmMessage').textContent = message;
    document.getElementById('appConfirmOverlay').hidden = false;
    setTimeout(function() {
      document.getElementById('appConfirmOk').focus();
    }, 0);
  });
}

function chooseDevRoot(continueStart) {
  api.choose_dev_path('portable_root').then(function(result){
    if (!result || !result.path) return;
    document.getElementById('devPortableRoot').value = result.path;
    renderDevValidation(result.validation);
    showSkStatus('开发盘目录已保存', 'success');
    if (continueStart && result.success !== false) startDevEnvironment();
  }).catch(function(){
    showSkStatus('选择开发盘目录失败', 'error');
  });
}

function validateDevEnvironment() {
  api.validate_dev_paths().then(renderDevValidation).catch(function(){
    renderDevValidation(null);
  });
}

function startDevEnvironment() {
  api.start_dev_environment().then(showDevOperation).catch(function(){
    showDevOperation({success:false,error:'启动调用失败'});
  });
}

function stopDevEnvironment() {
  api.stop_dev_environment().then(function(result){
    if (result && result.status === 'dirty_repositories') {
      confirmDirtyStop(result);
      return;
    }
    showDevOperation(result);
  }).catch(function(){
    showDevOperation({success:false,error:'安全收工调用失败'});
  });
}

function syncDependencyFiles() {
  showAppConfirm(
    '完整同步依赖',
    '将检查所有依赖目录中的新增文件和已跟踪文件变化，'+
    '文件较多时可能耗时较长。\n\n是否继续？'
  ).then(function(confirmed){
    if (!confirmed) return;
    return api.sync_dependency_files().then(showDevOperation);
  }).catch(function(){
    showDevOperation({success:false,error:'依赖完整同步调用失败'});
  });
}

function confirmDirtyStop(result) {
  var repositories = result.repositories || [];
  var lines = repositories.map(function(item){
    return '• '+(item.name||item.path)+'（'+item.change_count+' 项修改）';
  }).join('\n');
  showAppConfirm(
    '发现未提交修改',
    (result.message||'以下仓库存在未提交修改。')+
    '\n\n'+lines+
    '\n\n请先确认编辑器中的内容已经保存。确认后将关闭 VS Code 和 Codex。'
  ).then(function(confirmed){
    if (!confirmed) {
      showDevOperation({success:false,error:'已取消，未关闭任何程序。'});
      return;
    }
    return api.stop_dev_environment(true).then(showDevOperation);
  }).catch(function(){
    showDevOperation({success:false,error:'安全收工调用失败'});
  });
}

function initializeDevEnvironment() {
  showAppConfirm(
    '首次迁移',
    '首次迁移要求 Codex 和打开 Work 的 VS Code 已经退出。'+
    '程序会复制并校验 CodexHome、Work，然后创建目录联接。'+
    '\n\n是否继续？'
  ).then(function(confirmed){
    if (!confirmed) return;
    return api.initialize_dev_environment(true).then(function(result){
      if (!result || result.status !== 'target_not_empty') {
        showDevOperation(result);
        return;
      }
      return showAppConfirm(
        '采用 E 盘现有文件',
        (result.message||'目标目录已有文件。')+
        '\n\n确认后不会改写 E 盘文件，只会先备份当前源目录，'+
        '再让原路径链接到 E 盘目录。'
      ).then(function(adopt){
        if (!adopt) {
          showDevOperation({
            success:false,
            error:'已取消，未修改任何目录。'
          });
          return;
        }
        return api.initialize_dev_environment(true, true)
          .then(showDevOperation);
      });
    });
  }).catch(function(){
    showDevOperation({success:false,error:'首次迁移调用失败'});
  });
}

function repairDevLinks() {
  api.validate_dev_paths().then(function(validation){
    var checks = (validation&&validation.checks)||[];
    var allValid = checks.length > 0 && checks.every(function(item){
      return item.status === 'link_valid';
    });
    if (allValid) {
      showDevOperation({
        success:true,
        message:'链接均有效，无需修复。'
      });
      return;
    }
    return showAppConfirm(
      '修复链接',
      '确认删除指向错误目标的目录联接，并重新连接到当前配置的 E 盘目录？'
    ).then(function(confirmed){
      if (!confirmed) return;
      return api.repair_dev_links().then(showDevOperation);
    });
  }).catch(function(){
    showDevOperation({success:false,error:'链接修复调用失败'});
  });
}

window._onNotify = function(n) {
  var el = document.getElementById('notifyBanner');
  el.textContent = (n&&n.message)||'';
  el.style.display = 'block';
  clearTimeout(el._t);
  el._t = setTimeout(function(){ el.style.display = 'none'; }, 8000);
};

document.getElementById('btnOpenSk').addEventListener('click',function(){showPanel('sk')});
document.getElementById('btnSkBack').addEventListener('click',function(){showPanel('settings')});
document.getElementById('btnSettingsClose').addEventListener('click',function(){
  api.hide_window();
});
document.getElementById('btnSkClose').addEventListener('click',function(){
  api.hide_window();
});
document.getElementById('btnAddSk').addEventListener('click',addSk);
document.getElementById('btnSaveSk').addEventListener('click',saveSk);
document.getElementById('btnCancelSk').addEventListener('click',function(){
  document.getElementById('skFormCard').style.display = 'none';
});
document.getElementById('btnApplyGateway').addEventListener('click',applyGateway);
document.getElementById('btnRestoreGateway').addEventListener('click',restoreGateway);
document.getElementById('btnSaveGlobal').addEventListener('click',saveGlobal);
document.getElementById('btnSyncSave').addEventListener('click',saveSyncSettings);
document.getElementById('btnChooseSyncDir').addEventListener('click',chooseSyncDir);
document.getElementById('btnOpenSyncDir').addEventListener('click',openSyncDir);
document.getElementById('btnSyncMerge').addEventListener('click',function(){runSync('merge')});
document.getElementById('btnSyncPush').addEventListener('click',function(){runSync('push')});
document.getElementById('btnSyncPull').addEventListener('click',function(){runSync('pull')});
document.getElementById('btnSaveNextSk').addEventListener('click',saveManualNextSk);
document.getElementById('btnChooseDevRoot').addEventListener('click',function(){
  chooseDevRoot(false);
});
document.getElementById('btnAddDevWorkspaceFile').addEventListener(
  'click',
  function(){ addDevWorkspaces('file'); }
);
document.getElementById('btnAddDevWorkspaceFolder').addEventListener(
  'click',
  function(){ addDevWorkspaces('folder'); }
);
document.getElementById('btnAddDevMapping').addEventListener(
  'click', function(){ openDevMappingEditor(null); }
);
document.getElementById('btnDevValidate').addEventListener('click',validateDevEnvironment);
document.getElementById('btnDevStart').addEventListener('click',startDevEnvironment);
document.getElementById('btnDevStop').addEventListener('click',stopDevEnvironment);
document.getElementById('btnSyncDependencies').addEventListener('click',syncDependencyFiles);
document.getElementById('btnChooseDevMappingSource').addEventListener(
  'click', function(){ chooseDevMappingPath('devMappingSource'); }
);
document.getElementById('btnChooseDevMappingTarget').addEventListener(
  'click', function(){ chooseDevMappingPath('devMappingTarget'); }
);
document.getElementById('devMappingCancel').addEventListener(
  'click', closeDevMappingEditor
);
document.getElementById('devMappingSave').addEventListener(
  'click', saveDevMappingEditor
);
document.getElementById('devMappingOverlay').addEventListener(
  'click',
  function(event){
    if (event.target === this) closeDevMappingEditor();
  }
);
document.getElementById('appConfirmOk').addEventListener('click',function(){
  closeAppConfirm(true);
});
document.getElementById('appConfirmCancel').addEventListener('click',function(){
  closeAppConfirm(false);
});
document.getElementById('appConfirmOverlay').addEventListener(
  'click',
  function(event){
    if (event.target === this) closeAppConfirm(false);
  }
);
document.addEventListener('keydown',function(event){
  if (event.key === 'Escape' &&
      !document.getElementById('appConfirmOverlay').hidden) {
    event.preventDefault();
    closeAppConfirm(false);
  }
});

// ===== Model filter (names come from the platform response) =====
function renderModelFilter() {
  var box = document.getElementById('modelFilterList');
  if (!box) return;
  var h = '';
  if (!allModelNames.length) {
    h = '<div class="sk-hint">未获取到模型列表——点击右上角刷新后重试。</div>';
  }
  for (var i=0;i<allModelNames.length;i++) {
    var name = allModelNames[i];
    var checked = hiddenModels.indexOf(name)<0 ? ' checked' : '';
    h += '<label class="checkbox-row"><input type="checkbox" data-model="'+
         esc(name)+'"'+checked+'><span>'+esc(name)+'</span></label>';
  }
  box.innerHTML = h;
  var boxes = box.querySelectorAll('input[type=checkbox]');
  for (var j=0;j<boxes.length;j++) boxes[j].addEventListener('change', onModelToggle);
  document.getElementById('modelFilterHint').textContent = allModelNames.length
    ? '平台共 '+allModelNames.length+' 个模型；主界面只显示当日有调用记录的模型，取消勾选可永久隐藏' : '';
}

function onModelToggle() {
  var name = this.dataset.model;
  var index = hiddenModels.indexOf(name);
  if (this.checked && index>=0) hiddenModels.splice(index,1);
  else if (!this.checked && index<0) hiddenModels.push(name);
}

function loadModelNames() {
  ensureModelNames(function(){ renderModelFilter(); });
}

function ensureModelNames(callback) {
  if (allModelNames.length) { if (callback) callback(); return; }
  api.get_usage_data().then(function(d){
    var models = ((d||{}).usage||{}).models || {};
    allModelNames = [];
    for (var name in models) allModelNames.push(name);
    if (callback) callback();
  }).catch(function(){ if (callback) callback(); });
}

function loadEgressStatus() {
  api.get_egress_status().then(function(s){
    var box = document.getElementById('egressHint');
    if (!box || !s) return;
    if (s.use_system_proxy) {
      box.textContent = '当前：走系统代理（'+(s.system_proxy||'未检测到系统代理')+'）';
    } else if (s.source_address) {
      box.textContent = '当前出网：'+s.source_address+'（绑定物理网卡，虚拟网卡不接管）';
    } else {
      box.textContent = '未检测到物理网卡出口，按系统默认路由出网';
    }
  }).catch(function(){});
}

// ===== Settings =====
function loadForm() {
  api.get_settings().then(function(s){
    if(!s)return;
    document.getElementById('platformToken').value = s.platform_token || '';
    document.getElementById('platformCookie').value = s.platform_cookie || '';
    document.getElementById('refreshInterval').value = String(s.refresh_interval_minutes||10);
    T('toggleAlert',!!s.alert_enabled);
    T('toggleSystemProxy',!!s.use_system_proxy);
    T('toggleDirectInterface',s.direct_interface!==false);
    document.getElementById('alertBalance').value = s.alert_balance_threshold||10;
    document.getElementById('alertDaily').value = s.alert_daily_threshold||50;
    if(s.hidden_models)hiddenModels=s.hidden_models.slice();
    renderModelFilter();
    loadModelNames();
    loadEgressStatus();
    var cur=document.body.className.replace('theme-','')||'glass';
    document.querySelectorAll('.theme-opt').forEach(function(el){el.classList.toggle('active',el.dataset.theme===cur)});
    U();
  }).catch(function(){});
}
function T(id,on){var e=document.getElementById(id);if(on)e.classList.add('active');else e.classList.remove('active');}
function O(id){return document.getElementById(id).classList.contains('active');}
function U(){document.getElementById('alertSettings').style.display = O('toggleAlert')?'block':'none';}

document.querySelectorAll('.toggle-switch').forEach(function(el){el.addEventListener('click',function(){this.classList.toggle('active');U()})});
document.getElementById('btnToggleKey').addEventListener('click',function(){var i=document.getElementById('platformToken');i.type=i.type==='password'?'text':'password'});
document.getElementById('btnTestKey').addEventListener('click',function(){
  var k=document.getElementById('platformToken').value.trim();
  var c=document.getElementById('platformCookie').value.trim();
  if(!k){X('请输入平台Token','error');return;}
  X('测试中...','info');
  api.test_platform_token(k,c).then(function(r){X(r&&r.valid?'连接成功':'连接失败',r&&r.valid?'success':'error')});
});
function X(m,t){document.getElementById('keyStatus').innerHTML='<span class="status-badge '+t+'">'+m+'</span>';}

document.getElementById('btnSave').addEventListener('click',function(){
  var d={
    platform_token:document.getElementById('platformToken').value.trim(),
    platform_cookie:document.getElementById('platformCookie').value.trim(),
    refresh_interval_minutes:parseInt(document.getElementById('refreshInterval').value),
    alert_enabled:O('toggleAlert'),
    alert_balance_threshold:parseFloat(document.getElementById('alertBalance').value)||10,
    alert_daily_threshold:parseFloat(document.getElementById('alertDaily').value)||50,
    theme:document.body.className.replace('theme-',''),hidden_models:hiddenModels.slice(),
    use_system_proxy:O('toggleSystemProxy'),
    direct_interface:O('toggleDirectInterface'),
  };
  api.save_settings(JSON.stringify(d)).then(function(r){
    var ok=!r||r.success!==false;
    document.getElementById('saveStatus').innerHTML='<span class="status-badge '+
      (ok?'success':'error')+'">'+(ok?'已保存':'保存失败：'+esc(r.error||''))+'</span>';
    loadEgressStatus();
    if(window._onCfg)window._onCfg(d);
    startTimer(d.refresh_interval_minutes);
    setTimeout(function(){document.getElementById('saveStatus').innerHTML=''},4000);
  });
});

document.getElementById('btnBack').addEventListener('click',function(){showPanel('main')});

// ===== Init =====
api.get_settings().then(function(s){
  if(s){
    if(s.hidden_models)hiddenModels=s.hidden_models.slice();
    setTheme(s.theme||'glass');
    startTimer(s.refresh_interval_minutes||10);
  }
});
refreshData();
renderSkTabs();
renderManualNextSk();
ensureClearConvsButton();
startRecentTimer(5);
window._onCfg = function(d){
  if(d&&d.refresh_interval_minutes)startTimer(d.refresh_interval_minutes);
  if(d&&d.theme)setTheme(d.theme);
  if(d&&d.hidden_models)hiddenModels=d.hidden_models.slice();
  refreshData();
};

} // end setupApp
