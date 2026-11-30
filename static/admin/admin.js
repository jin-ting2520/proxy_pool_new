/*!
 * admin.js — ProxyPool 管理后台单页应用（纯原生 ES2018+，零外部依赖）
 * 页面：登录 / 概览 / 抓取源 / 实时配置 / 代理浏览 / 运行日志（含 API 门户外链）
 * 接口契约：docs/ADMIN_API.md（路径 / 方法 / 请求体 / 查询参数 / 响应字段严格一致）
 */
(function () {
  'use strict';

  /* ==================== 常量 ==================== */
  var API_BASE = '/admin/api';
  var CHART_RANGES = ['1h', '6h', '24h', '7d', '30d'];
  var LOG_TYPES = ['scheduler', 'checker', 'fetcher', 'api', 'launcher'];
  var SOURCE_CATEGORIES = ['国内', '国外', '开源列表', '其他'];
  /* v3.1：解析方式与后端 fetcher/sourceMeta.py PARSER_TYPES 保持一致 */
  var SOURCE_PARSERS = [
    { value: 'regex', label: '正则 regex', hint: '从响应文本用正则提取 ip:port；有捕获组时取前两组拼成 ip:port。' },
    { value: 'json', label: 'JSON 路径 json', hint: '把响应整体当作 JSON，按 json_path 定位列表，再用 ip/port 字段拼出代理。' },
    { value: 'json_embed', label: 'JSON 内嵌 json_embed', hint: '先用 regex 从页面中取出 JSON 文本，再按 JSON 字段解析。' },
    { value: 'xpath', label: 'XPath xpath', hint: '用 xpath_rows 选行，再用 xpath_ip / xpath_port 取行内文本。' },
    { value: 'xpath_js', label: 'XPath + JS xpath_js', hint: '同 XPath，但对取到的文本执行行内 JS 还原 IP（如 proxynova）。' },
    { value: 'base64_regex', label: 'Base64 正则 base64_regex', hint: '先用 regex 取出 base64 串并解码，再从解码后的文本提取 ip:port。' },
    { value: 'text', label: '纯文本 text', hint: '逐行扫描响应文本，按 regex（留空时用默认规则）提取 ip:port。' }
  ];
  var SOURCE_PARSER_FIELDS = {
    regex: ['regex'],
    json: ['json_path', 'json_ip_field', 'json_port_field', 'json_proxy_field'],
    json_embed: ['regex', 'json_path', 'json_ip_field', 'json_port_field', 'json_proxy_field'],
    xpath: ['xpath_rows', 'xpath_ip', 'xpath_port'],
    xpath_js: ['xpath_rows', 'xpath_ip', 'xpath_port'],
    base64_regex: ['regex'],
    text: []
  };
  /* v3.2：抓取源 metadata 元数据映射允许的键（与 handler/sourceHandler.py 一致） */
  var SOURCE_METADATA_KEYS = [
    'anonymity_field', 'anonymity_map', 'region_field', 'region_fields', 'proxy_type_field'
  ];
  var ANON_LABELS = {
    '2': '高匿', '1': '匿名', '0': '透明', '-1': '未知',
    '非HTTP代理': '未知', '未知/非HTTP': '未知'
  };
  var SOURCE_STATUS = {
    ok: { text: '正常', cls: 'ok' },
    degraded: { text: '降级', cls: 'warn' },
    fail: { text: '失败', cls: 'danger' },
    unknown: { text: '未知', cls: 'muted' },
    running: { text: '检测中', cls: 'info' }
  };
  var ACTION_LABELS = {
    fetch: '立即抓取',
    check: '立即检测',
    'source-check': '抓取源检测',
    'source-check-page': '抓取源批量检测',
    'region-backfill': '地区回填',
    'anonymity-backfill': '匿名回填'
  };
  /* 可下发到调度器的手动任务（source-check 由专用接口处理） */
  var ACTION_PATHS = {
    fetch: '/actions/fetch',
    check: '/actions/check',
    'region-backfill': '/actions/region-backfill',
    'anonymity-backfill': '/actions/anonymity-backfill'
  };
  /* v3.2.1 手动任务超时（毫秒）：超时仅转「后台运行」并降低轮询频率，不再判定为前端「已过期」 */
  var ACTION_TIMEOUT_MS = {
    fetch: 4 * 60 * 60 * 1000,
    check: 3 * 60 * 60 * 1000,
    'source-check': 60 * 60 * 1000,
    'region-backfill': 60 * 60 * 1000,
    'anonymity-backfill': 60 * 60 * 1000
  };
  var ACTION_DEFAULT_TIMEOUT_MS = 30 * 60 * 1000;
  var TASK_STATE_META = {
    queued: { text: '排队中', badgeClass: 'badge-info', dot: 'info' },
    running: { text: '执行中', badgeClass: 'badge-info', dot: 'info' },
    done: { text: '完成', badgeClass: 'badge-ok', dot: 'ok' },
    failed: { text: '失败', badgeClass: 'badge-danger', dot: 'danger' },
    expired: { text: '已过期', badgeClass: 'badge-warn', dot: 'warn' }
  };
  var SOURCE_TRIGGER_LABELS = {
    schedule: '定时', manual: '手动', api: '接口', system: '系统', startup: '启动'
  };
  var TOAST_ICONS = { success: '✓', error: '✕', warning: '!', info: 'i' };

  var state = {
    csrf: null,
    username: '',
    version: '',
    authenticated: false,
    route: null,
    chartRange: '24h',
    overview: null,
    chartData: null,
    chartSignature: '',
    actionTasks: new Map(),
    sources: null,
    sourceCheckRunning: false,
    config: null,
    configDirty: new Map(),
    proxies: {
      page: 1,
      page_size: 20,
      sort: 'last_time',
      order: 'desc',
      filters: { type: '', region: '', anonymous: '', q: '' },
      data: null,
      loading: false
    },
    logs: { type: 'scheduler', lines: 200, keyword: '', selected: '', files: [] },
    proxyServer: {
      data: null,
      loading: false,
      formLoaded: false,
      pollKey: 'proxyServer:status',
      countrySelection: [],
      countryDirty: false,
      countryPanelOpen: false
    },
    lastToast: { key: '', at: 0 }
  };

  /* ==================== 通用工具 ==================== */

  function el(id) { return document.getElementById(id); }

  function $all(selector, root) {
    return Array.prototype.slice.call((root || document).querySelectorAll(selector));
  }

  function esc(value) {
    return String(value === null || value === undefined ? '' : value).replace(/[&<>"']/g, function (ch) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch];
    });
  }

  function toNum(value) {
    if (value === null || value === undefined || value === '' || typeof value === 'boolean') return NaN;
    var number = Number(value);
    return isFinite(number) ? number : NaN;
  }

  function isNum(value) { return isFinite(toNum(value)); }

  function dash(value) {
    return value === null || value === undefined || value === '' ? '--' : String(value);
  }

  function pad2(value) { return value < 10 ? '0' + value : String(value); }

  function fmtNum(value, digits) {
    var number = toNum(value);
    if (!isFinite(number)) return '--';
    var places = typeof digits === 'number' ? digits : 0;
    try {
      return number.toLocaleString('zh-CN', { minimumFractionDigits: places, maximumFractionDigits: places });
    } catch (err) {
      return places ? number.toFixed(places) : String(Math.round(number));
    }
  }

  function fmtPct(value, digits) {
    var number = toNum(value);
    if (!isFinite(number)) return '--';
    var places = typeof digits === 'number' ? digits : 1;
    return number.toFixed(places) + '%';
  }

  function fmtDur(ms) {
    var number = toNum(ms);
    if (!isFinite(number) || number < 0) return '--';
    if (number < 1000) return Math.round(number) + ' ms';
    if (number < 60000) return (number / 1000).toFixed(number < 10000 ? 2 : 1) + ' s';
    if (number < 3600000) {
      var minutes = Math.floor(number / 60000);
      var seconds = Math.round((number % 60000) / 1000);
      return minutes + ' 分' + (seconds ? ' ' + seconds + ' 秒' : '');
    }
    return (number / 3600000).toFixed(1) + ' 小时';
  }

  function fmtBytes(bytes) {
    var number = toNum(bytes);
    if (!isFinite(number) || number < 0) return '--';
    var units = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];
    var index = 0;
    while (number >= 1024 && index < units.length - 1) {
      number /= 1024;
      index += 1;
    }
    return (index === 0 ? number : number.toFixed(number < 10 ? 2 : 1)) + ' ' + units[index];
  }

  function fmtUptime(seconds) {
    var total = toNum(seconds);
    if (!isFinite(total) || total < 0) return '--';
    var days = Math.floor(total / 86400);
    var hours = Math.floor((total % 86400) / 3600);
    var minutes = Math.floor((total % 3600) / 60);
    if (days > 0) return days + ' 天 ' + hours + ' 小时';
    if (hours > 0) return hours + ' 小时 ' + minutes + ' 分';
    return minutes + ' 分';
  }

  function fmtTime(value) { return dash(value); }

  /* 时间排序辅助：兼容 "YYYY-MM-DD HH:MM:SS"、epoch 秒/毫秒 */
  function parseTimeMs(value) {
    if (value === null || value === undefined || value === '') return 0;
    if (typeof value === 'number') {
      if (!isFinite(value) || value <= 0) return 0;
      return value > 1e12 ? value : value * 1000;
    }
    var text = String(value).trim();
    if (!text) return 0;
    if (/^\d{10,13}$/.test(text)) {
      var number = Number(text);
      return isFinite(number) ? (text.length <= 10 ? number * 1000 : number) : 0;
    }
    var ms = Date.parse(text.replace(' ', 'T'));
    return isFinite(ms) ? ms : 0;
  }

  function epochSecondsMs(value) {
    var number = toNum(value);
    return isFinite(number) && number > 0 ? number * 1000 : 0;
  }

  function actionTimeoutMs(command) {
    var key = String(command || '');
    return ACTION_TIMEOUT_MS[key] !== undefined ? ACTION_TIMEOUT_MS[key] : ACTION_DEFAULT_TIMEOUT_MS;
  }

  function taskStateMeta(stateValue, timedOut) {
    var meta = TASK_STATE_META[stateValue] ||
      { text: dash(stateValue), badgeClass: 'badge-info', dot: 'info' };
    if (timedOut && stateValue !== 'done' && stateValue !== 'failed' && stateValue !== 'expired') {
      return { text: '后台运行', badgeClass: 'badge-warn', dot: 'warn' };
    }
    return meta;
  }

  /* 手动任务 result 摘要（后端已精简为 fetched/saved/checked/... 等字段） */
  function formatTaskResult(result) {
    if (result === null || result === undefined) return '';
    if (typeof result !== 'object') return String(result);
    var parts = [];
    [
      ['fetched', '抓取'], ['saved', '入库'], ['checked', '检测'], ['alive', '存活'],
      ['removed', '移除'], ['resolved', '回填'], ['failed', '失败'],
      ['total', '共'], ['ok', '正常'], ['degraded', '降级'], ['fail', '失败'], ['skipped', '跳过']
    ].forEach(function (step) {
      var value = result[step[0]];
      if (value === undefined || value === null) return;
      parts.push(step[1] + ' ' + fmtNum(value));
    });
    if (!parts.length) {
      var keys = Object.keys(result);
      return keys.length ? keys.slice(0, 5).join('、') : '';
    }
    if (result.duration_ms !== undefined && result.duration_ms !== null) {
      parts.push('耗时 ' + fmtDur(result.duration_ms));
    }
    return parts.join(' · ');
  }

  function nowStamp() {
    var date = new Date();
    return String(date.getFullYear()) + pad2(date.getMonth() + 1) + pad2(date.getDate()) +
      '_' + pad2(date.getHours()) + pad2(date.getMinutes()) + pad2(date.getSeconds());
  }

  function debounce(fn, wait) {
    var timer = null;
    return function () {
      var args = Array.prototype.slice.call(arguments);
      var context = this;
      if (timer) clearTimeout(timer);
      timer = setTimeout(function () {
        timer = null;
        fn.apply(context, args);
      }, wait || 300);
    };
  }

  function findSource(name) {
    var list = (state.sources && state.sources.sources) || [];
    for (var i = 0; i < list.length; i += 1) {
      if (list[i].name === name) return list[i];
    }
    return null;
  }

  function setBtnLoading(button, loading) {
    if (!button) return;
    if (loading) {
      if (button.dataset.originalHtml === undefined) {
        button.dataset.originalHtml = button.innerHTML;
      }
      button.disabled = true;
      button.classList.add('is-loading');
      button.innerHTML = '<span class="spinner"></span>' + (button.dataset.loadingText || '处理中…');
    } else {
      button.disabled = false;
      button.classList.remove('is-loading');
      if (button.dataset.originalHtml !== undefined) {
        button.innerHTML = button.dataset.originalHtml;
        delete button.dataset.originalHtml;
      }
    }
  }

  function placeholderHtml(text, isError) {
    return '<div class="placeholder' + (isError ? ' error' : '') + '">' + esc(text) + '</div>';
  }

  function emptyRow(colspan, text) {
    return '<tr class="empty-row"><td colspan="' + colspan + '">' + esc(text) + '</td></tr>';
  }

  function loadingRow(colspan) {
    return '<tr class="loading-row"><td colspan="' + colspan + '">加载中…</td></tr>';
  }

  function sourceStatusMeta(status) {
    return SOURCE_STATUS[status] || SOURCE_STATUS.unknown;
  }

  function sourceParserMeta(parser) {
    var key = String(parser || '');
    for (var i = 0; i < SOURCE_PARSERS.length; i += 1) {
      if (SOURCE_PARSERS[i].value === key) return SOURCE_PARSERS[i];
    }
    return null;
  }

  function sourceTriggerLabel(trigger) {
    var key = String(trigger || '').trim();
    if (!key) return '--';
    return SOURCE_TRIGGER_LABELS[key] || key;
  }

  /* v3.2.3 上游代理不可用警告（overview.upstream：enabled=true 且 ok=false 时展示） */
  var UPSTREAM_WARNING_TEXT = '⚠ 上游代理不可用：需要代理的国外源将暂时跳过（状态显示为「降级」，不计入失败），上游恢复后自动继续';

  function upstreamWarningText(upstream) {
    if (!upstream || typeof upstream !== 'object') return '';
    if (!upstream.enabled || upstream.ok) return '';
    return UPSTREAM_WARNING_TEXT;
  }

  function renderUpstreamWarnings(data) {
    var upstream;
    if (data && data.upstream !== undefined) upstream = data.upstream;
    else upstream = state.overview ? state.overview.upstream : null;
    var text = upstreamWarningText(upstream);
    ['upstream-warn-sources', 'upstream-warn-dashboard'].forEach(function (id) {
      var node = el(id);
      if (!node) return;
      node.textContent = text;
      node.classList.toggle('hidden', !text);
      if (text) {
        var detail = [];
        if (upstream.checked_at) detail.push('检测于 ' + upstream.checked_at);
        var latency = toNum(upstream.latency_ms);
        if (isFinite(latency)) detail.push('延迟 ' + fmtNum(latency) + ' ms');
        if (upstream.error) detail.push(String(upstream.error));
        node.setAttribute('title', detail.join(' · '));
      } else {
        node.removeAttribute('title');
      }
    });
  }

  /* 抓取源页无 overview 轮询：进入时及每 30s 静默刷新上游状态 */
  async function refreshUpstreamStatus() {
    renderUpstreamWarnings(state.overview || {});
    try {
      var result = await api('/overview', { silent: true });
      var data = result.data || {};
      state.overview = data;
      renderUpstreamWarnings(data);
    } catch (err) {
      /* 静默失败：保持上一次状态，不影响抓取源表格 */
    }
  }

  function anonLabel(value) {
    var key = String(value);
    return ANON_LABELS[key] !== undefined ? ANON_LABELS[key] : dash(value);
  }

  function proxyTypeText(value) {
    if (Array.isArray(value)) return value.length ? value.join(' / ') : '--';
    if (value === null || value === undefined || value === '') return '--';
    return String(value);
  }

  function shellQuote(value) {
    return '<code>' + esc(value) + '</code>';
  }

  /* ==================== Toast ==================== */

  function toast(message, type, ttl) {
    var text = message === null || message === undefined ? '' : String(message);
    if (!text) return null;
    type = type || 'info';
    var now = Date.now();
    var key = type + '|' + text;
    if (state.lastToast.key === key && now - state.lastToast.at < 4000) return null;
    state.lastToast = { key: key, at: now };
    var container = el('toast-container');
    if (!container) return null;
    while (container.children.length >= 5) {
      container.removeChild(container.firstChild);
    }
    var node = document.createElement('div');
    node.className = 'toast toast-' + type;
    node.innerHTML = '<span class="toast-icon">' + esc(TOAST_ICONS[type] || TOAST_ICONS.info) + '</span>' +
      '<span class="toast-msg"></span>' +
      '<button type="button" class="toast-close" aria-label="关闭">×</button>';
    node.querySelector('.toast-msg').textContent = text;
    var remove = function () {
      if (!node.parentNode) return;
      node.classList.add('toast-out');
      setTimeout(function () {
        if (node.parentNode) node.parentNode.removeChild(node);
      }, 220);
    };
    node.querySelector('.toast-close').addEventListener('click', remove);
    container.appendChild(node);
    if (window.requestAnimationFrame) {
      window.requestAnimationFrame(function () { node.classList.add('toast-in'); });
    } else {
      node.classList.add('toast-in');
    }
    if (ttl !== 0) setTimeout(remove, ttl || 3000);
    return node;
  }

  /* ==================== 模态框 / 抽屉 ==================== */

  var modalState = { open: false, onClose: null };

  function openModal(options) {
    options = options || {};
    var titleNode = el('modal-title');
    if (titleNode) titleNode.textContent = options.title || '';
    var bodyNode = el('modal-body');
    if (bodyNode) {
      bodyNode.className = 'modal-body' + (options.bodyClass ? ' ' + options.bodyClass : '');
      bodyNode.innerHTML = '';
      if (typeof options.body === 'string') bodyNode.innerHTML = options.body;
      else if (options.body) bodyNode.appendChild(options.body);
    }
    var footNode = el('modal-foot');
    if (footNode) {
      footNode.innerHTML = '';
      (options.buttons || []).forEach(function (config) {
        var button = document.createElement('button');
        button.type = 'button';
        button.className = 'btn ' + (config.className || 'btn-ghost');
        button.textContent = config.label;
        button.addEventListener('click', function () {
          if (typeof config.onClick === 'function') config.onClick(button);
        });
        footNode.appendChild(button);
      });
    }
    var box = el('modal-box');
    if (box) {
      box.className = 'modal-box' + (options.wide ? ' modal-wide' : '') + (options.narrow ? ' modal-narrow' : '');
    }
    el('modal-root').classList.remove('hidden');
    document.body.classList.add('modal-open');
    modalState.open = true;
    modalState.onClose = typeof options.onClose === 'function' ? options.onClose : null;
    setTimeout(function () {
      var focusTarget = bodyNode ? bodyNode.querySelector('input, textarea, select') : null;
      if (!focusTarget) focusTarget = footNode ? footNode.querySelector('button') : null;
      if (focusTarget && typeof focusTarget.focus === 'function') focusTarget.focus();
    }, 30);
  }

  function closeModal() {
    if (!modalState.open) return;
    el('modal-root').classList.add('hidden');
    document.body.classList.remove('modal-open');
    modalState.open = false;
    var callback = modalState.onClose;
    modalState.onClose = null;
    if (callback) callback();
  }

  function confirmDialog(options) {
    options = options || {};
    return new Promise(function (resolve) {
      var done = false;
      var finish = function (value) {
        if (done) return;
        done = true;
        closeModal();
        resolve(value);
      };
      openModal({
        title: options.title || '确认操作',
        narrow: true,
        body: '<div class="confirm-text">' + esc(options.message || '确定执行该操作吗？') + '</div>',
        buttons: [
          { label: '取消', className: 'btn-ghost', onClick: function () { finish(false); } },
          { label: options.confirmText || '确认', className: options.danger ? 'btn-danger' : 'btn-primary', onClick: function () { finish(true); } }
        ],
        onClose: function () {
          if (!done) {
            done = true;
            resolve(false);
          }
        }
      });
    });
  }

  function confirmTyped(options) {
    options = options || {};
    var word = options.word || 'CLEAR';
    return new Promise(function (resolve) {
      var done = false;
      var finish = function (value) {
        if (done) return;
        done = true;
        closeModal();
        resolve(value);
      };
      openModal({
        title: options.title || '危险操作',
        narrow: true,
        body: '<div class="confirm-text">' + esc(options.message || '该操作不可恢复，请谨慎确认。') + '</div>' +
          '<div class="confirm-hint field"><span class="field-label">请输入 ' + shellQuote(word) + ' 以确认</span>' +
          '<input type="text" data-confirm-input autocomplete="off" spellcheck="false" placeholder="' + esc(word) + '"></div>',
        buttons: [
          { label: '取消', className: 'btn-ghost', onClick: function () { finish(false); } },
          { label: options.confirmText || '确认执行', className: options.danger === false ? 'btn-primary' : 'btn-danger', onClick: function (button) {
            if (button.dataset.ready !== '1') return;
            finish(true);
          } }
        ],
        onClose: function () {
          if (!done) {
            done = true;
            resolve(false);
          }
        }
      });
      var body = el('modal-body');
      var input = body ? body.querySelector('[data-confirm-input]') : null;
      var foot = el('modal-foot');
      var okButton = foot ? foot.querySelectorAll('button')[1] : null;
      if (okButton) okButton.disabled = true;
      if (input && okButton) {
        input.addEventListener('input', function () {
          var matched = input.value === word;
          okButton.disabled = !matched;
          okButton.dataset.ready = matched ? '1' : '0';
        });
      }
    });
  }

  function openDrawer(title, body) {
    var titleNode = el('drawer-title');
    if (titleNode) titleNode.textContent = title || '详情';
    var bodyNode = el('drawer-body');
    if (bodyNode) {
      bodyNode.innerHTML = '';
      if (typeof body === 'string') bodyNode.innerHTML = body;
      else if (body) bodyNode.appendChild(body);
    }
    el('drawer-root').classList.remove('hidden');
    document.body.classList.add('drawer-open');
  }

  function closeDrawer() {
    var root = el('drawer-root');
    if (root) root.classList.add('hidden');
    document.body.classList.remove('drawer-open');
  }

  /* ==================== 请求封装 ==================== */

  function ApiError(message, status, payload) {
    this.name = 'ApiError';
    this.message = message || '请求失败';
    this.status = status || 0;
    this.payload = payload || null;
    if (Error.captureStackTrace) Error.captureStackTrace(this, ApiError);
  }
  ApiError.prototype = Object.create(Error.prototype);
  ApiError.prototype.constructor = ApiError;

  function qs(params) {
    var parts = [];
    if (params) {
      Object.keys(params).forEach(function (key) {
        var value = params[key];
        if (value === null || value === undefined || value === '') return;
        parts.push(encodeURIComponent(key) + '=' + encodeURIComponent(value));
      });
    }
    return parts.length ? '?' + parts.join('&') : '';
  }

  var unauthorizedHandled = false;

  function handleUnauthorized() {
    if (unauthorizedHandled) return;
    unauthorizedHandled = true;
    setTimeout(function () { unauthorizedHandled = false; }, 1500);
    showLogin('登录已过期');
  }

  async function api(path, options) {
    options = options || {};
    var method = String(options.method || 'GET').toUpperCase();
    var headers = { Accept: 'application/json' };
    var body;
    if (options.body !== undefined) {
      headers['Content-Type'] = 'application/json; charset=utf-8';
      body = JSON.stringify(options.body);
    }
    if (method !== 'GET' && state.csrf) headers['X-CSRF-Token'] = state.csrf;
    var url = API_BASE + path + qs(options.query);
    var response;
    try {
      response = await fetch(url, {
        method: method,
        headers: headers,
        body: body,
        credentials: 'same-origin',
        cache: 'no-store'
      });
    } catch (err) {
      var networkError = new ApiError('网络请求失败，请检查服务是否可用', 0, null);
      if (!options.silent) toast(networkError.message, 'error');
      throw networkError;
    }
    var text = '';
    try { text = await response.text(); } catch (err) { text = ''; }
    var payload = null;
    if (text) {
      try { payload = JSON.parse(text); } catch (err) { payload = null; }
    }
    if (response.status === 401 && !options.keep401) {
      handleUnauthorized();
      throw new ApiError((payload && payload.error) || '登录已过期', 401, payload);
    }
    if (!response.ok) {
      var message = (payload && payload.error) || ('请求失败（HTTP ' + response.status + '）');
      if (!options.silent) toast(message, 'error');
      throw new ApiError(message, response.status, payload);
    }
    if (payload === null) {
      var parseError = new ApiError('响应解析失败', response.status, null);
      if (!options.silent) toast(parseError.message, 'error');
      throw parseError;
    }
    if (payload.ok === false) {
      var failMessage = payload.error || '请求失败';
      if (!options.silent) toast(failMessage, 'error');
      throw new ApiError(failMessage, response.status, payload);
    }
    return payload;
  }

  /* ==================== 轮询调度（页面隐藏暂停） ==================== */

  var pollers = new Map();
  var pollTimer = null;

  function pageVisible() { return document.visibilityState !== 'hidden'; }

  function ensurePollTimer() {
    if (pollTimer) return;
    pollTimer = setInterval(runDuePollers, 1000);
  }

  function addPoller(key, fn, interval) {
    pollers.set(key, { fn: fn, interval: Math.max(500, interval || 1000), running: false, last: 0 });
    ensurePollTimer();
  }

  function removePoller(key) { pollers.delete(key); }

  function removePollersByPrefix(prefix) {
    Array.from(pollers.keys()).forEach(function (key) {
      if (key.indexOf(prefix) === 0) pollers.delete(key);
    });
  }

  function clearPollers() { pollers.clear(); }

  function runDuePollers() {
    if (!state.authenticated || !pageVisible()) return;
    var now = Date.now();
    pollers.forEach(function (poller, key) {
      if (poller.running || now - poller.last < poller.interval) return;
      poller.last = now;
      poller.running = true;
      Promise.resolve().then(function () { return poller.fn(); }).catch(function (err) {
        if (!err || err.status !== 401) {
          console.warn('[poll] ' + key + ' 失败：' + (err && err.message ? err.message : err));
        }
      }).then(function () { poller.running = false; });
    });
  }

  function runPollersNow() {
    pollers.forEach(function (poller) { poller.last = 0; });
    runDuePollers();
  }

  /* ==================== 顶栏健康状态 ==================== */

  function setHealth(level, text, title) {
    var dot = el('health-dot');
    var label = el('health-text');
    var box = el('health-indicator');
    if (dot) dot.className = 'health-dot ' + (level || '');
    if (label) label.textContent = text;
    if (box) box.title = title || text;
  }

  async function loadHealth() {
    try {
      var result = await api('/health', { silent: true });
      var data = result.data || {};
      var level = 'ok';
      var text = '正常';
      var tips = [];
      if (data.status === 'degraded') { level = 'warn'; text = '降级'; }
      var redisOk = !(data.redis && data.redis.ok === false);
      var schedulerOnline = !(data.scheduler && data.scheduler.online === false);
      if (!redisOk) { level = 'bad'; text = 'Redis 异常'; }
      if (!schedulerOnline) { level = 'bad'; text = '调度器离线'; }
      tips.push('Redis：' + (redisOk ? '正常' : '异常') + (data.redis && data.redis.latency_ms !== undefined ? '（' + dash(data.redis.latency_ms) + ' ms）' : ''));
      tips.push('调度器：' + (schedulerOnline ? '在线' : '离线') + (data.scheduler && data.scheduler.heartbeat_age !== undefined ? '（心跳 ' + dash(data.scheduler.heartbeat_age) + ' s）' : ''));
      if (data.uptime_seconds !== undefined) tips.push('运行时长：' + fmtUptime(data.uptime_seconds));
      if (data.version) setVersion(data.version);
      setHealth(level, text, tips.join(' · '));
    } catch (err) {
      if (err && err.status === 401) return;
      setHealth('bad', '离线', '无法连接管理接口' + (err && err.message ? '：' + err.message : ''));
    }
  }

  /* ==================== 版本 / 登录 / 会话 ==================== */

  function setVersion(version) {
    if (!version) return;
    state.version = String(version);
    var text = 'v' + state.version;
    ['topbar-version', 'sidebar-version', 'login-version'].forEach(function (id) {
      var node = el(id);
      if (node) node.textContent = text;
    });
  }

  function showLoginView() {
    state.authenticated = false;
    state.route = null;
    state.csrf = null;
    clearPollers();
    var main = el('main-view');
    if (main) main.classList.add('hidden');
    var login = el('login-view');
    if (login) login.classList.remove('hidden');
    closeSidebar();
    closeDrawer();
    closeModal();
    setTimeout(function () {
      var input = el('login-username');
      if (input) input.focus();
    }, 60);
  }

  function showLogin(message) {
    showLoginView();
    if (message) toast(message, 'warning', 4000);
  }

  function showLoginError(message) {
    var box = el('login-error');
    if (!box) return;
    box.textContent = message || '';
    if (message) box.classList.remove('hidden');
    else box.classList.add('hidden');
  }

  async function doLogin() {
    var usernameInput = el('login-username');
    var passwordInput = el('login-password');
    var username = usernameInput ? usernameInput.value.trim() : '';
    var password = passwordInput ? passwordInput.value : '';
    showLoginError('');
    if (!username) { showLoginError('请输入账号'); if (usernameInput) usernameInput.focus(); return; }
    if (!password) { showLoginError('请输入密码'); if (passwordInput) passwordInput.focus(); return; }
    var submit = el('login-submit');
    setBtnLoading(submit, true);
    try {
      var result = await api('/login', {
        method: 'POST',
        body: { username: username, password: password },
        keep401: true,
        silent: true
      });
      var data = result.data || {};
      state.csrf = data.csrf || null;
      state.username = data.username || username;
      state.authenticated = true;
      if (passwordInput) passwordInput.value = '';
      showLoginError('');
      toast(result.message || '登录成功', 'success');
      enterApp();
    } catch (err) {
      var message = (err && err.message) || '登录失败';
      showLoginError(message);
      toast(message, 'error');
    } finally {
      setBtnLoading(submit, false);
    }
  }

  async function logout() {
    try {
      await api('/logout', { method: 'POST', silent: true });
    } catch (err) {
      /* 会话已失效时忽略 */
    }
    showLoginView();
    toast('已退出登录', 'success');
  }

  function enterApp() {
    state.authenticated = true;
    el('login-view').classList.add('hidden');
    el('main-view').classList.remove('hidden');
    closeSidebar();
    closeDrawer();
    setVersion(state.version);
    addPoller('health', loadHealth, 10000);
    loadHealth();
    state.route = null;
    handleRoute();
  }

  /* ==================== 路由 ==================== */

  var ROUTES = {
    dashboard: { pageId: 'page-dashboard', title: '概览', enter: enterDashboard, leave: leaveDashboard },
    sources: { pageId: 'page-sources', title: '抓取源', enter: enterSources, leave: leaveSources },
    config: { pageId: 'page-config', title: '实时配置', enter: enterConfig, leave: leaveConfig },
    proxies: { pageId: 'page-proxies', title: '代理浏览', enter: enterProxies, leave: leaveProxies },
    'proxy-server': { pageId: 'page-proxy-server', title: '代理服务器', enter: enterProxyServer, leave: leaveProxyServer },
    logs: { pageId: 'page-logs', title: '运行日志', enter: enterLogs, leave: leaveLogs }
  };

  function parseRoute() {
    var hash = String(window.location.hash || '').replace(/^#\/?/, '');
    var name = hash.split('?')[0];
    return name || 'dashboard';
  }

  function handleRoute() {
    if (!state.authenticated) return;
    var name = parseRoute();
    if (!ROUTES[name]) name = 'dashboard';
    if (state.route === name) return;
    if (state.route && ROUTES[state.route] && typeof ROUTES[state.route].leave === 'function') {
      ROUTES[state.route].leave();
    }
    state.route = name;
    $all('.page').forEach(function (page) { page.classList.add('hidden'); });
    var target = el(ROUTES[name].pageId);
    if (target) target.classList.remove('hidden');
    var title = el('page-title');
    if (title) title.textContent = ROUTES[name].title;
    setActiveNav(name);
    closeSidebar();
    var content = el('content');
    if (content) content.scrollTop = 0;
    if (window.location.hash !== '#/' + name) {
      try { window.history.replaceState(null, '', '#/' + name); } catch (err) { /* 忽略 */ }
    }
    ROUTES[name].enter();
  }

  function setActiveNav(route) {
    $all('#sidebar-nav .nav-item').forEach(function (item) {
      if (item.getAttribute('data-route') === route) item.classList.add('active');
      else item.classList.remove('active');
    });
  }

  function openSidebar() {
    var sidebar = el('sidebar');
    var backdrop = el('sidebar-backdrop');
    if (sidebar) sidebar.classList.add('open');
    if (backdrop) backdrop.classList.remove('hidden');
    var toggle = el('menu-toggle');
    if (toggle) toggle.setAttribute('aria-expanded', 'true');
  }

  function closeSidebar() {
    var sidebar = el('sidebar');
    var backdrop = el('sidebar-backdrop');
    if (sidebar) sidebar.classList.remove('open');
    if (backdrop) backdrop.classList.add('hidden');
    var toggle = el('menu-toggle');
    if (toggle) toggle.setAttribute('aria-expanded', 'false');
  }

  function refreshCurrentPage() {
    var name = state.route;
    if (!name || !ROUTES[name]) return;
    if (name === 'config' && state.configDirty.size > 0) {
      confirmDialog({
        title: '刷新配置',
        message: '当前有 ' + state.configDirty.size + ' 项未保存的修改，刷新后会丢失，确定继续吗？',
        confirmText: '继续刷新',
        danger: true
      }).then(function (confirmed) {
        if (!confirmed) return;
        if (ROUTES[name].leave) ROUTES[name].leave();
        ROUTES[name].enter();
        toast('已刷新', 'success', 1600);
      });
      return;
    }
    if (ROUTES[name].leave) ROUTES[name].leave();
    ROUTES[name].enter();
    toast('已刷新', 'success', 1600);
  }

  /* ==================== 顶栏任务动作 ==================== */

  function actionLabel(command) {
    return ACTION_LABELS[command] || command || '任务';
  }

  async function runAction(command, button) {
    var path = ACTION_PATHS[command];
    if (!path) {
      toast('不支持的操作：' + command, 'error');
      return;
    }
    setBtnLoading(button, true);
    try {
      var result = await api(path, { method: 'POST', silent: true });
      var data = result.data || {};
      toast(result.message || '命令已下发', 'success');
      trackAction(data.task_id, command);
    } catch (err) {
      if (err && err.status === 401) return;
      toast((err && err.message) || '命令下发失败', 'error');
    } finally {
      setBtnLoading(button, false);
    }
  }

  async function runSourceCheckAction(button) {
    setBtnLoading(button, true);
    try {
      var result = await api('/actions/source-check', { method: 'POST', silent: true });
      var data = result.data || {};
      toast(result.message || '抓取源检测命令已下发', 'success');
      trackAction(data.task_id, 'source-check');
    } catch (err) {
      if (err && err.status === 401) return;
      toast((err && err.message) || '命令下发失败', 'error');
    } finally {
      setBtnLoading(button, false);
    }
  }

  function removeActionPollers(taskId) {
    removePoller('action:' + taskId);
    removePoller('action-slow:' + taskId);
  }

  function trackAction(taskId, command, initialState) {
    if (!taskId) return;
    state.actionTasks.set(String(taskId), {
      taskId: String(taskId),
      command: command || '',
      state: initialState || 'queued',
      createdAt: Date.now(),
      startedAt: '',
      finishedAt: '',
      error: '',
      result: null,
      timedOut: false,
      notified: false
    });
    renderRecentTasks(state.overview || {});
    addPoller('action:' + taskId, function () { return pollAction(taskId); }, 2000);
  }

  /* source-check 是 SourceChecker 独立任务：用 /sources/check/status 轮询并映射为任务状态 */
  function sourceCheckTaskProgress(record, progress) {
    progress = progress || {};
    var total = toNum(progress.total) || 0;
    var done = toNum(progress.done) || 0;
    var running = !!progress.running;
    var sameTask = !progress.task_id || String(progress.task_id) === String(record.taskId);
    var data = {
      state: record.state,
      started_at: progress.started_at || '',
      finished_at: progress.finished_at || '',
      error: progress.error || '',
      result: null
    };
    if (!sameTask) return data;
    if (running) {
      data.state = 'running';
      return data;
    }
    var results = Array.isArray(progress.results) ? progress.results : [];
    var okCount = 0;
    var degradedCount = 0;
    var failCount = 0;
    results.forEach(function (item) {
      var status = item && item.status;
      if (status === 'ok') okCount += 1;
      else if (status === 'degraded') degradedCount += 1;
      else if (status === 'fail') failCount += 1;
    });
    if (progress.finished_at && done >= total) {
      data.state = progress.error ? 'failed' : 'done';
      data.result = { total: total, ok: okCount, degraded: degradedCount, fail: failCount };
    }
    return data;
  }

  function notifyActionFinished(record) {
    if (!record || record.notified) return;
    if (record.state !== 'done' && record.state !== 'failed' && record.state !== 'expired') return;
    record.notified = true;
    removeActionPollers(record.taskId);
    if (record.state === 'done') {
      toast(actionLabel(record.command) + '已完成', 'success', 4000);
    } else if (record.state === 'failed') {
      toast(actionLabel(record.command) + '失败' + (record.error ? '：' + record.error : ''), 'error', 6000);
    } else {
      toast(actionLabel(record.command) + '已过期（调度器未领取）', 'warning', 6000);
    }
  }

  async function pollAction(taskId) {
    var record = state.actionTasks.get(taskId);
    if (!record) { removeActionPollers(taskId); return; }
    if (record.notified) { removeActionPollers(taskId); return; }
    if (!record.timedOut) {
      var limit = actionTimeoutMs(record.command);
      if (Date.now() - record.createdAt > limit) {
        /* 单源不限量后「立即抓取」可能执行超过 10 分钟：保留任务记录标记「后台运行」，
           停止 2s 高频轮询改为 60s 低频刷新，最终状态以 /actions/status 或 overview.tasks 为准 */
        record.timedOut = true;
        record.timeoutMs = limit;
        removePoller('action:' + taskId);
        addPoller('action-slow:' + taskId, function () { return pollAction(taskId); }, 60000);
        renderRecentTasks(state.overview || {});
      }
    }
    try {
      var data;
      if (record.command === 'source-check') {
        var statusResult = await api('/sources/check/status', { silent: true });
        data = sourceCheckTaskProgress(record, statusResult.data || {});
      } else {
        var result = await api('/actions/status', { query: { task_id: taskId }, silent: true });
        data = result.data || {};
      }
      record.state = data.state || record.state;
      record.error = data.error || '';
      if (data.result !== undefined) record.result = data.result;
      record.startedAt = data.started_at || record.startedAt;
      record.finishedAt = data.finished_at || record.finishedAt;
      if (record.state === 'done' || record.state === 'failed' || record.state === 'expired') {
        record.timedOut = false;
      }
      renderRecentTasks(state.overview || {});
      if (record.state === 'done' || record.state === 'failed' || record.state === 'expired') {
        if (record.command === 'source-check' && state.route === 'sources') {
          /* 抓取源页已有批量检测完成 Toast（pollSourceCheck），这里只收尾不重复提示 */
          record.notified = true;
          removeActionPollers(taskId);
        } else {
          notifyActionFinished(record);
        }
        if (record.state === 'done' && state.route === 'dashboard') loadOverview();
      }
    } catch (err) {
      if (err && err.status === 401) {
        removeActionPollers(taskId);
        return;
      }
      if (err && err.status === 404 && record.timedOut) {
        /* 后台任务记录已被后端清理：停止低频轮询，保留一条说明 */
        removeActionPollers(taskId);
        record.error = '任务记录已不可查询（可能已被清理）';
        renderRecentTasks(state.overview || {});
        return;
      }
      /* 其他错误保留轮询，等待下次重试 */
    }
  }

  /* 用 overview.tasks（后端最近任务）同步本地任务状态，完成/失败时补发 Toast */
  function reconcileActionTasks(tasks) {
    if (!Array.isArray(tasks) || !tasks.length) return;
    tasks.forEach(function (task) {
      if (!task || !task.task_id) return;
      var record = state.actionTasks.get(String(task.task_id));
      if (!record) return;
      record.state = task.state || record.state;
      record.error = task.error || record.error || '';
      if (task.result !== undefined) record.result = task.result;
      record.startedAt = task.started_at || record.startedAt;
      record.finishedAt = task.finished_at || record.finishedAt;
      if (record.state === 'done' || record.state === 'failed' || record.state === 'expired') {
        record.timedOut = false;
      }
      if (!record.notified && state.route === 'dashboard') {
        notifyActionFinished(record);
      }
    });
  }

  /* ==================== 通用小图标（内联 SVG） ==================== */

  function svgIcon(inner) {
    return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" ' +
      'stroke-linecap="round" stroke-linejoin="round">' + inner + '</svg>';
  }
  function iconGrid() {
    return svgIcon('<rect x="3.5" y="3.5" width="7" height="7" rx="1.5"/><rect x="13.5" y="3.5" width="7" height="7" rx="1.5"/>' +
      '<rect x="3.5" y="13.5" width="7" height="7" rx="1.5"/><rect x="13.5" y="13.5" width="7" height="7" rx="1.5"/>');
  }
  function iconDownload() {
    return svgIcon('<path d="M12 4v10"/><path d="M8.4 10.6 12 14.2l3.6-3.6"/><path d="M4.5 17.5v1A1.5 1.5 0 0 0 6 20h12a1.5 1.5 0 0 0 1.5-1.5v-1"/>');
  }
  function iconDatabase() {
    return svgIcon('<ellipse cx="12" cy="5.6" rx="7.2" ry="2.9"/><path d="M4.8 5.6v6c0 1.6 3.22 2.9 7.2 2.9s7.2-1.3 7.2-2.9v-6"/>' +
      '<path d="M4.8 11.6v6c0 1.6 3.22 2.9 7.2 2.9s7.2-1.3 7.2-2.9v-6"/>');
  }
  function iconPulse() {
    return svgIcon('<path d="M3 12h4l2.2-5.4 4.2 10.8L16 12h5"/>');
  }
  function iconCpu() {
    return svgIcon('<rect x="6" y="6" width="12" height="12" rx="2"/><rect x="9.5" y="9.5" width="5" height="5" rx="1"/>' +
      '<path d="M9 3.5v2.5M15 3.5v2.5M9 18v2.5M15 18v2.5M3.5 9H6M3.5 15H6M18 9h2.5M18 15h2.5"/>');
  }
  function iconLayers() {
    return svgIcon('<path d="m12 3.6 8 4.2-8 4.2-8-4.2z"/><path d="m4.6 12.3 7.4 3.9 7.4-3.9"/><path d="m4.6 16.5 7.4 3.9 7.4-3.9"/>');
  }

  function fmtCompact(value) {
    var number = toNum(value);
    if (!isFinite(number)) return '--';
    var abs = Math.abs(number);
    if (abs >= 100000000) return (number / 100000000).toFixed(1) + '亿';
    if (abs >= 10000) return (number / 10000).toFixed(abs >= 100000 ? 0 : 1) + '万';
    return fmtNum(number);
  }

  function fmtLoad(loadAvg) {
    if (!Array.isArray(loadAvg) || !loadAvg.length) return '--';
    var first = toNum(loadAvg[0]);
    return isFinite(first) ? first.toFixed(2) : '--';
  }

  function sumValues(list, key) {
    var total = 0;
    (Array.isArray(list) ? list : []).forEach(function (item) {
      var value = toNum(item && item[key]);
      if (isFinite(value)) total += value;
    });
    return total;
  }

  function destroyChartsIn(root) {
    if (!root || !window.PPCharts) return;
    $all('.pp-chart', root).forEach(function (node) { window.PPCharts.destroy(node); });
  }

  /* ==================== 概览页 ==================== */

  function enterDashboard() {
    var cards = el('stat-cards');
    if (cards && !cards.children.length) {
      cards.innerHTML = new Array(6).join('<div class="stat-card skeleton-card"></div>') + '<div class="stat-card skeleton-card"></div>';
    }
    loadOverview();
    loadCharts(true);
    addPoller('dash:overview', loadOverview, 15000);
    addPoller('dash:charts', function () { return loadCharts(false); }, 60000);
  }

  function leaveDashboard() {
    removePollersByPrefix('dash:');
  }

  async function loadOverview() {
    try {
      var result = await api('/overview', { silent: true });
      var data = result.data || {};
      state.overview = data;
      if (data.version) setVersion(data.version);
      reconcileActionTasks(data.tasks);
      renderUpstreamWarnings(data);
      renderStatCards(data);
      renderRecentTasks(data);
      renderLifecycleChart();
    } catch (err) {
      if (err && err.status === 401) return;
      if (!state.overview) {
        var cards = el('stat-cards');
        if (cards) cards.innerHTML = placeholderHtml('统计数据加载失败：' + (err.message || '未知错误'), true);
        toast('概览数据加载失败：' + (err.message || '未知错误'), 'error');
      }
    }
  }

  /* v3.3.0 代理生命周期大盘：组合 overview（池/本轮抓取/检测）与 charts（各源产出/状态） */
  function lifecyclePayload() {
    if (!state.overview || !state.chartData) return null;
    var overview = state.overview || {};
    var charts = state.chartData || {};
    var pool = overview.pool || {};
    var fetchRun = (overview.fetch || {}).last_run || {};
    var checkRun = (overview.check || {}).last_run || {};
    var statusList = Array.isArray(charts.source_status) ? charts.source_status : [];
    var yieldList = Array.isArray(charts.source_yield) ? charts.source_yield : [];
    var yieldMap = {};
    yieldList.forEach(function (item) {
      if (item && item.name) yieldMap[String(item.name)] = item;
    });
    var sources = statusList.filter(function (item) {
      return item && item.enabled !== false;
    }).map(function (item) {
      var name = String(item.name || '');
      var yieldItem = yieldMap[name] || {};
      return {
        name: name,
        label: item.label || name,
        /* v3.3.1：fetchAll = 该源最近一次全量抓取的全部代理数，缺省回退到时间范围抓取/检测数量 */
        fetchAll: isNum(yieldItem.last_fetched) ? toNum(yieldItem.last_fetched) :
          (isNum(yieldItem.fetched) ? toNum(yieldItem.fetched) : (isNum(item.count) ? toNum(item.count) : 0)),
        alive: isNum(yieldItem.alive) ? toNum(yieldItem.alive) : (isNum(item.valid) ? toNum(item.valid) : 0),
        statusText: sourceStatusMeta(item.status || 'unknown').text
      };
    });
    var fetchedTotal = isNum(pool.fetched_total) ? toNum(pool.fetched_total) : 0;
    var poolTotal = isNum(pool.total) ? toNum(pool.total) : 0;
    var validTotal = 0;
    sources.forEach(function (item) { validTotal += item.alive; });
    var payload = {
      range: charts.range || state.chartRange,
      generatedAt: charts.generated_at || overview.now || '',
      sources: sources,
      fetchedTotal: fetchedTotal,
      poolTotal: poolTotal,
      validTotal: validTotal,
      invalidTotal: Math.max(0, fetchedTotal - validTotal),
      removed: isNum(checkRun.removed) ? toNum(checkRun.removed) : 0,
      fetched: isNum(fetchRun.fetched) ? toNum(fetchRun.fetched) : 0,
      saved: isNum(fetchRun.saved) ? toNum(fetchRun.saved) : 0,
      checked: isNum(checkRun.checked) ? toNum(checkRun.checked) : 0,
      alive: isNum(checkRun.alive) ? toNum(checkRun.alive) : 0,
      fetchAt: fetchRun.finished_at || fetchRun.started_at || '',
      checkAt: checkRun.finished_at || checkRun.started_at || '',
      types: pool.types || {}
    };
    payload.empty = !sources.length && !payload.fetchedTotal && !payload.fetched && !payload.saved &&
      !payload.poolTotal && !payload.checked && !payload.removed;
    return payload;
  }

  function renderLifecycleChart() {
    var node = el('chart-lifecycle');
    if (!node || !window.PPCharts || typeof window.PPCharts.lifecycle !== 'function') return;
    var payload = lifecyclePayload();
    if (!payload) return;
    window.PPCharts.lifecycle(node, payload);
  }

  function statCardHtml(options) {
    var meta = (options.meta || []).map(function (line) { return '<div>' + line + '</div>'; }).join('');
    return '<div class="stat-card' + (options.tone ? ' tone-' + options.tone : '') + '">' +
      '<div class="stat-head">' + (options.icon ? '<span class="stat-icon">' + options.icon + '</span>' : '') +
      '<span class="stat-label">' + esc(options.label) + '</span></div>' +
      '<div class="stat-value">' + (options.value === undefined ? '--' : options.value) + '</div>' +
      (meta ? '<div class="stat-meta">' + meta + '</div>' : '') +
      (options.extra || '') +
      '</div>';
  }

  function renderStatCards(data) {
    var container = el('stat-cards');
    if (!container) return;
    destroyChartsIn(container);
    var pool = data.pool || {};
    var sources = data.sources || {};
    var apiData = data.api || {};
    var system = data.system || {};
    var memory = system.memory || {};
    var redis = data.redis || {};
    var aliveRate = toNum(pool.alive_rate);
    var cpu = toNum(system.cpu_percent);
    var memPercent = toNum(memory.percent);
    var sourceTotal = toNum(sources.total);
    var sourceOk = toNum(sources.ok);
    var sourceFail = toNum(sources.fail);
    var sourceDegraded = toNum(sources.degraded);
    var sourceTone = sourceFail > 0 ? 'danger' : (sourceDegraded > 0 ? 'warn' : 'ok');

    var cards = [];
    cards.push(statCardHtml({
      icon: iconGrid(),
      label: '代理总数',
      tone: 'cyan',
      value: fmtNum(pool.total),
      meta: [
        '存活率 <b>' + (isFinite(aliveRate) ? fmtPct(aliveRate, 2) : '--') + '</b>',
        '更新于 ' + esc(fmtTime(pool.updated_at))
      ],
      extra: '<div class="spark" data-spark="pool"></div>'
    }));
    cards.push(statCardHtml({
      icon: iconDownload(),
      label: '累计抓取',
      value: fmtNum(pool.fetched_total),
      meta: [
        '代理类型 <b>' + Object.keys(pool.types || {}).length + '</b> 种',
        '匿名分档 <b>' + Object.keys(pool.anonymous || {}).length + '</b> 档'
      ]
    }));
    cards.push(statCardHtml({
      icon: iconDatabase(),
      label: '抓取源健康',
      tone: sourceTone,
      value: fmtNum(sourceOk) + '<span class="unit">/ ' + fmtNum(sourceTotal) + '</span>',
      meta: [
        '启用 <b>' + fmtNum(sources.enabled) + '</b> · 降级 <b>' + fmtNum(sources.degraded) + '</b> · 失败 <b>' + fmtNum(sources.fail) + '</b>',
        '最近检测 ' + esc(fmtTime(sources.last_check))
      ]
    }));
    cards.push(statCardHtml({
      icon: iconPulse(),
      label: 'API 请求',
      value: fmtNum(apiData.requests_total),
      meta: [
        '近 1 小时 <b>' + fmtNum(apiData.requests_1h) + '</b>',
        '错误 <b>' + fmtNum(apiData.errors_total) + '</b> · 近 1h <b>' + fmtNum(apiData.errors_1h) + '</b>'
      ]
    }));
    cards.push(statCardHtml({
      icon: iconCpu(),
      label: 'CPU / 内存',
      tone: cpu >= 85 ? 'danger' : (cpu >= 70 ? 'warn' : 'ok'),
      value: (isFinite(cpu) ? cpu.toFixed(1) : '--') + '<span class="unit">%</span>',
      meta: [
        '内存 <b>' + (isFinite(memPercent) ? fmtPct(memPercent) : '--') + '</b> · 负载 <b>' + fmtLoad(system.load_avg) + '</b>',
        '核心 <b>' + fmtNum(system.cpu_count) + '</b> · 运行 <b>' + fmtUptime(system.uptime_seconds) + '</b>'
      ],
      extra: '<div class="mini-gauges"><div class="mini-gauge" data-gauge="cpu"></div><div class="mini-gauge" data-gauge="mem"></div></div>'
    }));
    cards.push(statCardHtml({
      icon: iconLayers(),
      label: 'Redis 内存',
      tone: redis.ok === false ? 'danger' : '',
      value: esc(dash(redis.used_memory_human)),
      meta: [
        '键 <b>' + fmtNum(redis.keys !== undefined ? redis.keys : redis.dbsize) + '</b> · 连接 <b>' + fmtNum(redis.connected_clients) + '</b>',
        '命中率 <b>' + (isNum(redis.hit_rate) ? fmtPct(redis.hit_rate) : '--') + '</b>'
      ]
    }));

    container.innerHTML = cards.join('');
    drawStatCharts();
  }

  function drawStatCharts() {
    if (!window.PPCharts) return;
    var container = el('stat-cards');
    if (!container) return;
    var spark = container.querySelector('[data-spark="pool"]');
    if (spark) {
      var trend = state.chartData && state.chartData.pool_trend;
      var series = trend && Array.isArray(trend.series) ? trend.series : [];
      var totalSeries = null;
      for (var i = 0; i < series.length; i += 1) {
        if (series[i] && (series[i].name === '总数' || i === 0)) { totalSeries = series[i]; break; }
      }
      window.PPCharts.sparkline(spark, {
        data: totalSeries && Array.isArray(totalSeries.data) ? totalSeries.data : [],
        color: '#22d3ee',
        fill: true
      });
    }
    var overview = state.overview || {};
    var system = overview.system || {};
    var cpu = toNum(system.cpu_percent);
    var memPercent = toNum((system.memory || {}).percent);
    var cpuGauge = container.querySelector('[data-gauge="cpu"]');
    if (cpuGauge) {
      window.PPCharts.gauge(cpuGauge, { value: isFinite(cpu) ? cpu : 0, text: 'CPU' });
    }
    var memGauge = container.querySelector('[data-gauge="mem"]');
    if (memGauge) {
      window.PPCharts.gauge(memGauge, { value: isFinite(memPercent) ? memPercent : 0, text: '内存' });
    }
  }

  /* 任务行 HTML（调度器状态卡 / 最近运行卡共用） */
  function renderTaskRowHtml(row) {
    return '<div class="task-row">' +
      '<span class="status-dot ' + esc(row.dot) + ' task-dot"></span>' +
      '<div class="task-main"><div class="task-title">' + esc(row.title) +
      (row.badge ? ' <span class="badge ' + esc(row.badgeClass) + ' task-badge">' + esc(row.badge) + '</span>' : '') +
      '</div><div class="task-meta">' + esc(row.meta) + '</div></div></div>';
  }

  function renderTaskCard(box, rows, emptyText) {
    if (!box) return;
    if (!rows || !rows.length) {
      box.innerHTML = '<div class="placeholder">' + esc(emptyText) + '</div>';
      return;
    }
    box.innerHTML = rows.map(renderTaskRowHtml).join('');
  }

  function renderRecentTasks(data) {
    data = data || {};
    var now = Date.now();
    var schedulerRows = [];
    var runRows = [];

    function pushRow(list, row) {
      if (!row) return;
      row.sortTs = isNum(row.sortTs) ? Number(row.sortTs) : 0;
      row.order = isNum(row.order) ? Number(row.order) : 0;
      list.push(row);
    }

    /* ---------- 调度器状态卡：调度器 / 服务端 / 定时任务（按 next_run 升序） ---------- */
    var scheduler = data.scheduler || {};
    var server = data.server || {};
    if (data.scheduler || data.server) {
      pushRow(schedulerRows, {
        dot: scheduler.online ? 'ok' : 'danger',
        title: '调度器',
        badge: scheduler.online ? '在线' : '离线',
        badgeClass: scheduler.online ? 'badge-ok' : 'badge-danger',
        meta: scheduler.online
          ? '心跳 ' + dash(scheduler.heartbeat_age) + ' s · PID ' + dash(scheduler.pid) + ' · 启动于 ' + fmtTime(scheduler.started_at)
          : '调度器未运行，定时任务不会执行',
        sortTs: now,
        order: 0
      });
      pushRow(schedulerRows, {
        dot: server.online ? 'ok' : 'danger',
        title: '服务端',
        badge: server.online ? '在线' : '离线',
        badgeClass: server.online ? 'badge-ok' : 'badge-danger',
        meta: 'Worker ' + fmtNum(server.workers) + ' · 心跳 ' + dash(server.heartbeat_age) + ' s · 运行 ' + fmtUptime(server.uptime_seconds),
        sortTs: now,
        order: 1
      });
    }
    var jobs = (Array.isArray(scheduler.jobs) ? scheduler.jobs : []).slice();
    jobs.sort(function (a, b) {
      return parseTimeMs(a && a.next_run) - parseTimeMs(b && b.next_run);
    });
    jobs.forEach(function (job, index) {
      pushRow(schedulerRows, {
        dot: 'info',
        title: '定时任务 · ' + dash(job.name || job.id),
        badge: '已排程',
        badgeClass: 'badge-info',
        meta: '下次运行 ' + fmtTime(job.next_run),
        sortTs: 0,
        order: 10 + index
      });
    });

    /* ---------- 最近运行卡：抓取 / 检测 / 源检测（按运行 epoch 或开始时间；无运行记录时不占行） ---------- */
    var lastFetch = (data.fetch || {}).last_run || null;
    if (lastFetch) {
      pushRow(runRows, {
        dot: lastFetch.error ? 'danger' : (lastFetch.finished_at ? 'ok' : 'muted'),
        title: '最近抓取',
        badge: lastFetch.error ? '异常' : (lastFetch.finished_at ? '完成' : '--'),
        badgeClass: lastFetch.error ? 'badge-danger' : 'badge-ok',
        meta: lastFetch.started_at
          ? '开始 ' + fmtTime(lastFetch.started_at) + ' · 抓取 ' + fmtNum(lastFetch.fetched) + ' · 入库 ' + fmtNum(lastFetch.saved) + ' · 耗时 ' + fmtDur(lastFetch.duration_ms) + ' · 触发 ' + dash(lastFetch.trigger)
          : '暂无抓取记录',
        sortTs: epochSecondsMs(lastFetch.epoch) || parseTimeMs(lastFetch.finished_at) || parseTimeMs(lastFetch.started_at),
        order: 20
      });
    }
    var lastCheck = (data.check || {}).last_run || null;
    if (lastCheck) {
      pushRow(runRows, {
        dot: lastCheck.error ? 'danger' : (lastCheck.finished_at ? 'ok' : 'muted'),
        title: '最近检测',
        badge: lastCheck.error ? '异常' : (lastCheck.finished_at ? '完成' : '--'),
        badgeClass: lastCheck.error ? 'badge-danger' : 'badge-ok',
        meta: lastCheck.started_at
          ? '开始 ' + fmtTime(lastCheck.started_at) + ' · 检测 ' + fmtNum(lastCheck.checked) + ' · 存活 ' + fmtNum(lastCheck.alive) + ' · 移除 ' + fmtNum(lastCheck.removed) + ' · 耗时 ' + fmtDur(lastCheck.duration_ms)
          : '暂无检测记录',
        sortTs: epochSecondsMs(lastCheck.epoch) || parseTimeMs(lastCheck.finished_at) || parseTimeMs(lastCheck.started_at),
        order: 21
      });
    }
    var sourceCheck = data.source_check || {};
    var lastSourceRun = sourceCheck.last_run || null;
    if (sourceCheck.running || lastSourceRun) {
      lastSourceRun = lastSourceRun || {};
      pushRow(runRows, {
        dot: sourceCheck.running ? 'info' : (lastSourceRun.finished_at ? 'ok' : 'muted'),
        title: '最近抓取源检测',
        badge: sourceCheck.running ? '运行中' : (lastSourceRun.finished_at ? '完成' : '--'),
        badgeClass: sourceCheck.running ? 'badge-info' : 'badge-ok',
        meta: lastSourceRun.started_at
          ? '开始 ' + fmtTime(lastSourceRun.started_at) + ' · 共 ' + fmtNum(lastSourceRun.total) + ' · 正常 ' + fmtNum(lastSourceRun.ok) + ' · 降级 ' + fmtNum(lastSourceRun.degraded) + ' · 失败 ' + fmtNum(lastSourceRun.fail)
          : '暂无抓取源检测记录',
        sortTs: parseTimeMs(lastSourceRun.finished_at) || parseTimeMs(lastSourceRun.started_at),
        order: 22
      });
    }

    /* ---------- 最近运行卡：手动任务（后端 overview.tasks 与本机 actionTasks 按 task_id 合并去重） ---------- */
    var taskMap = new Map();
    (Array.isArray(data.tasks) ? data.tasks : []).forEach(function (task) {
      if (!task || !task.task_id) return;
      var id = String(task.task_id);
      var local = state.actionTasks.get(id) || null;
      taskMap.set(id, {
        taskId: id,
        command: task.command || (local && local.command) || '',
        state: task.state || (local && local.state) || 'queued',
        createdAt: epochSecondsMs(task.created_epoch) || parseTimeMs(task.created_at) ||
          (local && local.createdAt) || 0,
        createdAtText: task.created_at || '',
        startedAt: task.started_at || (local && local.startedAt) || '',
        finishedAt: task.finished_at || (local && local.finishedAt) || '',
        error: task.error || (local && local.error) || '',
        result: task.result !== undefined ? task.result : (local && local.result),
        timedOut: !!(local && local.timedOut &&
          task.state !== 'done' && task.state !== 'failed' && task.state !== 'expired')
      });
    });
    state.actionTasks.forEach(function (local, id) {
      if (taskMap.has(id)) return;
      taskMap.set(id, {
        taskId: id,
        command: local.command || '',
        state: local.state || 'queued',
        createdAt: local.createdAt || 0,
        createdAtText: '',
        startedAt: local.startedAt || '',
        finishedAt: local.finishedAt || '',
        error: local.error || '',
        result: local.result,
        timedOut: !!local.timedOut
      });
    });
    taskMap.forEach(function (task) {
      var meta = taskStateMeta(task.state, task.timedOut);
      var parts = ['任务 ' + dash(task.taskId)];
      if (task.createdAtText) parts.push('创建 ' + task.createdAtText);
      if (task.startedAt) parts.push('开始 ' + task.startedAt);
      if (task.finishedAt) parts.push('完成 ' + task.finishedAt);
      var resultText = formatTaskResult(task.result);
      if (resultText) parts.push(resultText);
      if (task.error) parts.push(task.error);
      if (task.timedOut) {
        var minutes = task.createdAt ? Math.max(0, Math.floor((now - task.createdAt) / 60000)) : 0;
        parts.push('任务仍在后台执行（已超过 ' + minutes + ' 分钟），最终状态见最近任务或稍后刷新');
      }
      pushRow(runRows, {
        dot: meta.dot,
        title: '手动任务 · ' + actionLabel(task.command),
        badge: meta.text,
        badgeClass: meta.badgeClass,
        meta: parts.join(' · '),
        sortTs: task.createdAt,
        order: 10
      });
    });

    /* ---------- 最近运行卡：按时间倒序（同一时间按 type 稳定排序） ---------- */
    runRows.sort(function (a, b) {
      if (b.sortTs !== a.sortTs) return b.sortTs - a.sortTs;
      return a.order - b.order;
    });

    renderTaskCard(el('scheduler-status'), schedulerRows, '暂无调度器状态');
    renderTaskCard(el('recent-tasks'), runRows, '暂无运行记录');
  }

  async function loadCharts(force) {
    try {
      var result = await api('/charts', { query: { range: state.chartRange }, silent: true });
      var data = result.data || {};
      state.chartData = data;
      var updated = el('dash-updated');
      if (updated) updated.textContent = '图表更新于 ' + fmtTime(data.generated_at);
      var signature = JSON.stringify(data);
      if (!force && signature === state.chartSignature) return;
      state.chartSignature = signature;
      drawCharts(data);
    } catch (err) {
      if (err && err.status === 401) return;
      if (!state.chartData) {
        var updated = el('dash-updated');
        if (updated) updated.textContent = '图表数据加载失败';
        toast('图表数据加载失败：' + (err.message || '未知错误'), 'error');
      }
    }
  }

  function drawCharts(data) {
    if (!window.PPCharts) return;
    var poolTrend = data.pool_trend || {};
    var typeDistribution = Array.isArray(data.type_distribution) ? data.type_distribution : [];
    var anonDistribution = Array.isArray(data.anonymous_distribution) ? data.anonymous_distribution : [];
    var regionTop = Array.isArray(data.region_top) ? data.region_top : [];
    var sourceStatus = Array.isArray(data.source_status) ? data.source_status : [];
    var apiTrend = data.api_trend || {};

    window.PPCharts.line(el('chart-pool-trend'), {
      labels: Array.isArray(poolTrend.labels) ? poolTrend.labels : [],
      series: (Array.isArray(poolTrend.series) ? poolTrend.series : []).map(function (item) {
        return {
          name: dash(item && item.name),
          data: item && Array.isArray(item.data) ? item.data : []
        };
      }),
      area: true,
      beginAtZero: true,
      yFormatter: fmtCompact
    });

    window.PPCharts.donut(el('chart-type-dist'), {
      items: typeDistribution.map(function (item) {
        return { name: dash(item && item.name), value: item && item.value };
      }),
      centerText: { title: '总数', value: fmtNum(sumValues(typeDistribution, 'value')) },
      legend: true
    });

    window.PPCharts.bar(el('chart-anon-dist'), {
      items: anonDistribution.map(function (item) {
        /* 后端已把 -1 / 历史“非HTTP代理”归一为「未知」，这里再做一层兜底映射 */
        return { name: anonLabel(item && item.name), value: item && item.value };
      }),
      yFormatter: fmtCompact
    });

    window.PPCharts.bar(el('chart-region-top'), {
      items: regionTop.map(function (item) {
        return { name: dash(item && item.name), value: item && item.count };
      }),
      horizontal: true,
      yFormatter: fmtCompact
    });

    renderSourceStatusList(sourceStatus);

    window.PPCharts.line(el('chart-api-trend'), {
      labels: Array.isArray(apiTrend.labels) ? apiTrend.labels : [],
      series: [
        { name: '请求', data: Array.isArray(apiTrend.requests) ? apiTrend.requests : [] },
        { name: '错误', axis: 'right', data: Array.isArray(apiTrend.errors) ? apiTrend.errors : [] }
      ],
      area: true,
      beginAtZero: true,
      yFormatter: fmtCompact
    });

    renderLifecycleChart();
    drawStatCharts();
  }

  function renderSourceStatusList(list) {
    var box = el('source-status-list');
    if (!box) return;
    if (!Array.isArray(list) || !list.length) {
      box.innerHTML = placeholderHtml('暂无抓取源状态');
      return;
    }
    box.innerHTML = list.slice(0, 30).map(function (item) {
      item = item || {};
      var meta = sourceStatusMeta(item.status);
      var rate = toNum(item.success_rate);
      var errorTip = item.error ? ' title="' + esc(item.error) + '"' : '';
      return '<div class="status-row"' + errorTip + '>' +
        '<span class="status-dot ' + meta.cls + '"></span>' +
        '<div class="status-main">' +
        '<div class="status-name">' + esc(dash(item.label || item.name)) + '</div>' +
        '<div class="status-sub">' + esc(dash(item.name)) + ' · ' + esc(fmtTime(item.last_check)) + ' · ' + esc(fmtDur(item.duration_ms)) + '</div>' +
        '</div>' +
        '<div class="status-metrics">' +
        '<span>数量 <b>' + fmtNum(item.count) + '</b></span>' +
        '<span>有效 <b>' + fmtNum(item.valid) + '</b></span>' +
        '<span>成功率 <b>' + (isFinite(rate) ? fmtPct(rate) : '--') + '</b></span>' +
        '</div></div>';
    }).join('');
  }

  function applyChartRange(range) {
    if (CHART_RANGES.indexOf(range) < 0) return;
    state.chartRange = range;
    $all('#dash-range button').forEach(function (button) {
      if (button.getAttribute('data-range') === range) button.classList.add('active');
      else button.classList.remove('active');
    });
    loadCharts(true);
  }

  /* ==================== 抓取源页 ==================== */

  function enterSources() {
    loadSources();
    pollSourceCheckOnce();
    refreshUpstreamStatus();
    addPoller('sources:upstream', refreshUpstreamStatus, 30000);
  }

  function leaveSources() {
    removePollersByPrefix('sources:');
  }

  async function loadSources(options) {
    options = options || {};
    var quiet = !!options.quiet;
    var tbody = el('source-tbody');
    if (tbody && !state.sources && !quiet) tbody.innerHTML = loadingRow(14);
    try {
      var result = await api('/sources', { silent: true });
      state.sources = result.data || { sources: [] };
      renderSourceTable();
    } catch (err) {
      if (err && err.status === 401) return;
      if (!quiet && !state.sources) {
        if (tbody) tbody.innerHTML = emptyRow(14, '抓取源加载失败：' + (err.message || '未知错误'));
        toast('抓取源加载失败：' + (err.message || '未知错误'), 'error');
      }
    }
  }

  function currentSourceFilters() {
    var search = el('source-search');
    var status = el('source-status-filter');
    return {
      keyword: search ? String(search.value || '').trim().toLowerCase() : '',
      status: status ? String(status.value || 'all') : 'all'
    };
  }

  function renderSourceTable() {
    var tbody = el('source-tbody');
    if (!tbody) return;
    var data = state.sources || { sources: [] };
    var list = Array.isArray(data.sources) ? data.sources : [];
    var filters = currentSourceFilters();
    var filtered = list.filter(function (item) {
      if (filters.keyword) {
        var haystack = [item.name, item.label, item.description, item.category, item.parser]
          .join(' ').toLowerCase();
        if (haystack.indexOf(filters.keyword) < 0) return false;
      }
      var status = (item.stats && item.stats.status) || 'unknown';
      if (filters.status === 'enabled') return !!item.enabled;
      if (filters.status === 'disabled') return !item.enabled;
      if (filters.status && filters.status !== 'all') return status === filters.status;
      return true;
    });
    var builtinCount = 0;
    var enabledCount = 0;
    list.forEach(function (item) {
      if (isBuiltinSource(item)) builtinCount += 1;
      if (item.enabled) enabledCount += 1;
    });
    var info = el('source-count-info');
    if (info) {
      var builtinTotal = isNum(data.builtin) ? toNum(data.builtin) : builtinCount;
      var text = '共 ' + fmtNum(list.length) + ' 个抓取源 · 启用 ' + fmtNum(isNum(data.enabled) ? toNum(data.enabled) : enabledCount) +
        ' · 内置 ' + fmtNum(builtinTotal) + ' · 自定义 ' + fmtNum(list.length - builtinTotal);
      if (filtered.length !== list.length) text += ' · 筛选出 ' + filtered.length + ' 个';
      info.textContent = text;
    }
    if (!filtered.length) {
      tbody.innerHTML = emptyRow(14, list.length ? '没有符合筛选条件的抓取源' : '暂无抓取源');
      return;
    }
    tbody.innerHTML = filtered.map(sourceRowHtml).join('');
  }

  function sourceRowHtml(item) {
    var stats = item.stats || {};
    var meta = sourceStatusMeta(stats.status || 'unknown');
    var builtin = isBuiltinSource(item);
    var rate = toNum(stats.success_rate);
    var errorTip = stats.error ? ' title="' + esc(stats.error) + '"' : '';
    var parser = String(item.parser || '').trim();
    var parserMeta = sourceParserMeta(parser);
    var metadata = item.metadata && typeof item.metadata === 'object' && !Array.isArray(item.metadata)
      ? item.metadata : null;
    var metadataTag = '';
    if (metadata && Object.keys(metadata).length) {
      var metadataSummary = '';
      try { metadataSummary = JSON.stringify(metadata); } catch (err) { metadataSummary = ''; }
      if (metadataSummary.length > 160) metadataSummary = metadataSummary.slice(0, 157) + '…';
      metadataTag = ' <span class="tag tag-meta" title="' + esc('元数据映射：' + metadataSummary) + '">元数据</span>';
    }
    var parserCell = (parser
      ? '<span class="tag tag-parser" title="' + esc(parserMeta ? parserMeta.hint : parser) + '">' + esc(parser) + '</span>'
      : '<span class="faint">--</span>') + metadataTag;
    var fetchInfo = item.fetch && typeof item.fetch === 'object' ? item.fetch : {};
    var fetchAt = fetchInfo.last_at ? fmtTime(fetchInfo.last_at) : '--';
    var fetchTip = fetchInfo.last_at
      ? ' title="上次抓取 ' + esc(isNum(fetchInfo.last_count) ? String(toNum(fetchInfo.last_count)) : '--') +
        ' 条 · 触发方式 ' + esc(sourceTriggerLabel(fetchInfo.trigger)) + '"'
      : '';
    var fetchButton = item.enabled
      ? '<button type="button" class="btn btn-xs" data-action="fetch" title="立即抓取该源并校验入池（全量抓取 + raw 校验）">立即抓取</button>'
      : '<span class="btn-wrap" title="该源已禁用，请先启用后再抓取">' +
        '<button type="button" class="btn btn-xs" data-action="fetch" disabled title="该源已禁用，请先启用后再抓取">立即抓取</button></span>';
    var urls = Array.isArray(item.urls) ? item.urls : [];
    var pages = toNum(item.pages);
    var urlCell = urls.length ? fmtNum(urls.length) : '<span class="faint">未配置</span>';
    if (urls.length && isFinite(pages) && pages > 1) urlCell += ' <span class="faint">× ' + fmtNum(pages) + ' 页</span>';
    var urlTip = urls.length
      ? ' title="' + esc(urls.slice(0, 3).join('  ·  ') + (urls.length > 3 ? '  等 ' + urls.length + ' 个地址' : '')) + '"'
      : '';
    var metaText = parserMeta ? parserMeta.label : parser;
    return '<tr data-name="' + esc(item.name) + '">' +
      '<td><span class="status-dot ' + meta.cls + '"' + errorTip + '></span><span class="status-text">' + esc(meta.text) + '</span></td>' +
      '<td><div class="cell-main">' + esc(item.name) + '</div>' +
      '<div class="cell-sub">' + esc(dash(item.label)) + '</div></td>' +
      '<td>' + (builtin ? '<span class="tag">内置</span>' : '<span class="tag tag-accent">自定义</span>') + '</td>' +
      '<td>' + esc(dash(item.category)) + '</td>' +
      '<td>' + parserCell + '</td>' +
      '<td class="nowrap"' + urlTip + '>' + urlCell + '</td>' +
      '<td><label class="switch"><input type="checkbox" data-action="toggle" ' + (item.enabled ? 'checked' : '') + '><span class="slider"></span></label></td>' +
      '<td class="nowrap">' + esc(fmtTime(stats.last_check)) + '</td>' +
      '<td class="nowrap"' + fetchTip + '>' + esc(fetchAt) + '</td>' +
      '<td class="nowrap">' + fmtNum(stats.count) + ' / ' + fmtNum(stats.valid) + '</td>' +
      '<td class="nowrap">' + fmtDur(stats.duration_ms) + '</td>' +
      '<td class="nowrap">' + (isFinite(rate) ? fmtPct(rate) : '--') + '</td>' +
      '<td class="nowrap">' + fmtNum(stats.consecutive_failures === undefined ? 0 : stats.consecutive_failures) + '</td>' +
      '<td class="col-actions"><div class="table-actions">' +
      fetchButton +
      '<button type="button" class="btn btn-xs btn-ghost" data-action="test" title="试抓该源并统计条数/合法率，不写入代理池；「立即抓取」才是全量抓取并校验入池">检测可用性</button>' +
      '<button type="button" class="btn btn-xs btn-ghost" data-action="edit" title="' + esc(metaText ? '编辑（解析方式：' + metaText + '）' : '编辑') + '">编辑</button>' +
      (builtin
        ? '<button type="button" class="btn btn-xs btn-ghost" data-action="reset" title="把该内置源恢复为默认种子配置">恢复默认</button>'
        : '<button type="button" class="btn btn-xs btn-danger-ghost" data-action="delete">删除</button>') +
      '<button type="button" class="btn btn-xs btn-ghost" data-action="history">历史</button>' +
      '</div></td></tr>';
  }

  function isBuiltinSource(item) {
    return !!(item && (item.builtin === true || item.type === 'builtin'));
  }

  async function toggleSource(name, enabled, input) {
    if (input) input.disabled = true;
    try {
      var result = await api('/sources/' + encodeURIComponent(name) + '/toggle', {
        method: 'POST',
        body: { enabled: !!enabled },
        silent: true
      });
      toast(result.message || (enabled ? '已启用' : '已禁用'), 'success');
      var source = findSource(name);
      if (source) source.enabled = !!enabled;
      renderSourceTable();
      loadSources();
    } catch (err) {
      if (input) input.checked = !enabled;
      if (err && err.status !== 401) toast((err && err.message) || '操作失败', 'error');
    } finally {
      if (input) input.disabled = false;
    }
  }

  /* v3.2.2 按源立即抓取：下发 fetch 任务后沿用任务轮询/后台运行逻辑 */
  async function fetchSourceNow(name, button) {
    var source = findSource(name);
    var label = source && source.label ? source.label : name;
    setBtnLoading(button, true);
    try {
      var result = await api('/sources/' + encodeURIComponent(name) + '/fetch', {
        method: 'POST',
        silent: true
      });
      var data = result.data || {};
      toast('已开始抓取 ' + label, 'success');
      if (data.task_id) trackAction(data.task_id, data.command || 'fetch');
    } catch (err) {
      if (err && err.status === 401) return;
      var message = (err && err.message) || '抓取任务下发失败';
      var code = err && err.payload && err.payload.code;
      if (code === 'source_disabled') message = (err && err.message) || '该源已禁用，请先启用后再抓取';
      else if (code === 'scheduler_offline') message = (err && err.message) || '调度器未运行，无法下发抓取任务';
      toast(message, 'error');
    } finally {
      setBtnLoading(button, false);
    }
  }

  async function testSource(name, button) {
    setBtnLoading(button, true);
    try {
      var result = await api('/sources/' + encodeURIComponent(name) + '/test', { method: 'POST', silent: true });
      var data = result.data || {};
      var meta = sourceStatusMeta(data.status || 'unknown');
      var rows = [
        ['状态', '<span class="status-dot ' + meta.cls + '"></span> ' + esc(meta.text)],
        ['抓取数量', fmtNum(data.count)],
        ['有效数量', fmtNum(data.valid)],
        ['成功率', isNum(data.success_rate) ? fmtPct(data.success_rate) : '--'],
        ['耗时', fmtDur(data.duration_ms)],
        ['连续失败', fmtNum(data.consecutive_failures)],
        ['检测时间', esc(fmtTime(data.checked_at))],
        ['错误', data.error ? esc(data.error) : '--']
      ];
      var html = '<div class="detail-list">' + rows.map(function (row) {
        return '<div class="detail-row"><span class="detail-label">' + esc(row[0]) + '</span>' +
          '<span class="detail-value">' + row[1] + '</span></div>';
      }).join('') + '</div>';
      if (Array.isArray(data.samples) && data.samples.length) {
        html += '<pre class="detail-samples">' + esc(data.samples.slice(0, 20).join('\n')) + '</pre>';
      }
      openModal({
        title: '单源检测 · ' + name,
        narrow: true,
        body: html,
        buttons: [{ label: '关闭', className: 'btn-primary', onClick: closeModal }]
      });
      if (data.status === 'ok') toast('检测完成：正常（有效 ' + fmtNum(data.valid) + ' 个）', 'success');
      else if (data.status === 'degraded') toast('检测完成：降级' + (data.error ? '（' + data.error + '）' : ''), 'warning', 5000);
      else toast('检测完成：失败' + (data.error ? '（' + data.error + '）' : ''), 'error', 5000);
      loadSources();
    } catch (err) {
      if (err && err.status !== 401) toast((err && err.message) || '检测失败', 'error');
    } finally {
      setBtnLoading(button, false);
    }
  }

  async function deleteSource(name) {
    var confirmed = await confirmDialog({
      title: '删除抓取源',
      message: '确定删除自定义抓取源「' + name + '」吗？该操作不可恢复。',
      confirmText: '删除',
      danger: true
    });
    if (!confirmed) return;
    try {
      var result = await api('/sources/' + encodeURIComponent(name), { method: 'DELETE', silent: true });
      toast(result.message || '已删除', 'success');
      if (state.sources && Array.isArray(state.sources.sources)) {
        state.sources.sources = state.sources.sources.filter(function (item) { return item.name !== name; });
      }
      loadSources();
    } catch (err) {
      if (err && err.status !== 401) toast((err && err.message) || '删除失败', 'error');
    }
  }

  async function resetSource(name, button) {
    var source = findSource(name);
    var label = source && source.label ? source.label : name;
    var confirmed = await confirmDialog({
      title: '恢复默认配置',
      message: '确定把内置抓取源「' + label + '」恢复为默认配置吗？当前对 URL、请求头、解析规则、分页等字段的修改都会丢失，恢复后立即生效。',
      confirmText: '恢复默认',
      danger: true
    });
    if (!confirmed) return;
    setBtnLoading(button, true);
    try {
      var result = await api('/sources/' + encodeURIComponent(name) + '/reset', {
        method: 'POST',
        body: {},
        silent: true
      });
      toast(result.message || '已恢复默认配置', 'success');
      if (modalState.open) closeModal();
      await loadSources();
    } catch (err) {
      if (err && err.status !== 401) toast((err && err.message) || '恢复默认失败', 'error');
    } finally {
      setBtnLoading(button, false);
    }
  }

  async function openSourceHistory(name) {
    var source = findSource(name);
    var label = source && source.label ? source.label : name;
    openDrawer('检测历史 · ' + label, '<div class="loading-block">加载中</div>');
    try {
      var result = await api('/sources/history', { query: { name: name, limit: 100 }, silent: true });
      var events = result.data && Array.isArray(result.data.events) ? result.data.events : [];
      var body = el('drawer-body');
      if (!events.length) {
        if (body) body.innerHTML = placeholderHtml('暂无检测历史');
        return;
      }
      if (body) {
        body.innerHTML = '<div class="history-list">' + events.map(function (event) {
          var meta = sourceStatusMeta(event.status || 'unknown');
          return '<div class="history-item">' +
            '<div class="history-head"><span class="status-dot ' + meta.cls + '"></span><b>' + esc(meta.text) + '</b>' +
            '<span class="time">' + esc(fmtTime(event.checked_at)) + '</span>' +
            (event.trigger ? '<span class="tag">' + esc(event.trigger) + '</span>' : '') + '</div>' +
            '<div class="history-meta"><span>数量 ' + fmtNum(event.count) + '</span>' +
            '<span>有效 ' + fmtNum(event.valid) + '</span>' +
            '<span>耗时 ' + fmtDur(event.duration_ms) + '</span></div>' +
            (event.error ? '<div class="history-error">' + esc(event.error) + '</div>' : '') +
            '</div>';
        }).join('') + '</div>';
      }
    } catch (err) {
      var body = el('drawer-body');
      if (body) body.innerHTML = placeholderHtml('检测历史加载失败：' + (err.message || '未知错误'), true);
      if (err && err.status !== 401) toast('检测历史加载失败', 'error');
    }
  }

  async function startSourceCheck(button) {
    setBtnLoading(button, true);
    try {
      var result = await api('/sources/check', { method: 'POST', body: {}, silent: true });
      var data = result.data || {};
      toast(result.message || ('已开始检测 ' + fmtNum(data.total) + ' 个抓取源'), 'success');
      state.sourceCheckRunning = true;
      addPoller('sourceCheck', pollSourceCheck, 1500);
      pollSourceCheck();
    } catch (err) {
      if (err && err.status === 401) return;
      if (err && err.status === 409) {
        toast(err.message || '已有抓取源检测任务正在运行', 'warning', 4000);
        state.sourceCheckRunning = true;
        addPoller('sourceCheck', pollSourceCheck, 1500);
        pollSourceCheck();
      } else {
        toast((err && err.message) || '启动检测失败', 'error');
      }
    } finally {
      setBtnLoading(button, false);
    }
  }

  async function pollSourceCheckOnce() {
    try {
      var result = await api('/sources/check/status', { silent: true });
      var data = result.data || {};
      if (data.running) {
        renderSourceCheckProgress(data);
        addPoller('sourceCheck', pollSourceCheck, 1500);
      } else {
        renderSourceCheckProgress(null);
      }
    } catch (err) {
      /* 状态接口失败不打扰用户 */
    }
  }

  function renderSourceCheckProgress(data) {
    var box = el('source-check-progress');
    var bar = el('source-check-bar');
    var text = el('source-check-text');
    if (!box) return;
    if (!data || (!data.running && !data.total)) {
      box.classList.add('hidden');
      return;
    }
    box.classList.remove('hidden');
    var total = toNum(data.total) || 0;
    var done = toNum(data.done) || 0;
    var percent = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0;
    if (bar) bar.style.width = percent + '%';
    if (!text) return;
    if (data.running) {
      text.textContent = '检测中 ' + done + '/' + total + (data.current ? ' · ' + data.current : '') + '（' + percent + '%）';
      return;
    }
    var results = Array.isArray(data.results) ? data.results : [];
    var okCount = results.filter(function (item) { return item.status === 'ok'; }).length;
    var failCount = results.filter(function (item) { return item.status === 'fail'; }).length;
    text.textContent = '检测完成 ' + done + '/' + total + ' · 正常 ' + okCount + ' · 失败 ' + failCount;
  }

  async function pollSourceCheck() {
    try {
      var result = await api('/sources/check/status', { silent: true });
      var data = result.data || {};
      renderSourceCheckProgress(data);
      if (data.running) {
        state.sourceCheckRunning = true;
        return;
      }
      removePoller('sourceCheck');
      state.sourceCheckRunning = false;
      var results = Array.isArray(data.results) ? data.results : [];
      var okCount = results.filter(function (item) { return item.status === 'ok'; }).length;
      var degradedCount = results.filter(function (item) { return item.status === 'degraded'; }).length;
      var failCount = results.filter(function (item) { return item.status === 'fail'; }).length;
      toast('抓取源检测完成：正常 ' + okCount + ' · 降级 ' + degradedCount + ' · 失败 ' + failCount, failCount ? 'warning' : 'success', 5000);
      setTimeout(function () {
        var box = el('source-check-progress');
        if (box) box.classList.add('hidden');
      }, 5000);
      if (state.route === 'sources') loadSources();
      if (state.route === 'dashboard') loadCharts(true);
    } catch (err) {
      if (err && err.status === 401) removePoller('sourceCheck');
    }
  }

  /* ---------- 新增 / 编辑表单 ---------- */

  function fieldHtml(label, control, hint, className, attrs) {
    return '<div class="field' + (className ? ' ' + className : '') + '"' + (attrs ? ' ' + attrs : '') + '>' +
      '<div class="field-label">' + label + '</div>' + control +
      (hint ? '<div class="field-hint">' + esc(hint) + '</div>' : '') +
      '<div class="field-error"></div></div>';
  }

  function clearFormErrors(root) {
    $all('.field', root).forEach(function (field) { field.classList.remove('has-error'); });
    $all('.field-error', root).forEach(function (node) { node.textContent = ''; });
  }

  function markFieldError(root, name, message) {
    var node = root.querySelector('[name="' + name + '"]');
    if (!node) return;
    var field = node.closest ? node.closest('.field') : null;
    if (!field) return;
    field.classList.remove('hidden');
    field.classList.add('has-error');
    var errorNode = field.querySelector('.field-error');
    if (errorNode) errorNode.textContent = message;
  }

  function applyFormErrors(root, errors) {
    Object.keys(errors).forEach(function (key) { markFieldError(root, key, errors[key]); });
    var first = root.querySelector('.field.has-error');
    if (first && first.scrollIntoView) first.scrollIntoView({ block: 'nearest' });
  }

  /* 新源默认值（与 handler/sourceHandler.py 的 DEFAULT_REQUEST_FIELDS / DEFAULT_PARSE_FIELDS 一致） */
  function sourceDefaults() {
    return {
      name: '', label: '', type: 'custom', builtin: false, enabled: true,
      category: '其他', description: '', interval: 0, priority: 0,
      method: 'GET', use_proxy: false, timeout: 15, verify_tls: false,
      headers: {}, post_json: null, delay: 0,
      urls: [], pages: 1, page_start: 1, page_size: 0, follow: null,
      parser: 'regex', regex: '', json_path: '',
      json_ip_field: 'ip', json_port_field: 'port', json_proxy_field: '',
      xpath_rows: '', xpath_ip: '', xpath_port: '',
      default_port: 0, encoding: '', concurrency: 0, max_items: 0,
      metadata: {}
    };
  }

  function sourceJsonText(value, fallback) {
    if (value === null || value === undefined || value === '') return fallback || '';
    if (typeof value === 'string') return value;
    try { return JSON.stringify(value, null, 2); } catch (err) { return fallback || ''; }
  }

  function sourceSectionStart(title, sub) {
    return '<section class="form-section"><div class="form-section-head"><h4>' + esc(title) + '</h4>' +
      (sub ? '<span>' + esc(sub) + '</span>' : '') + '</div><div class="form-grid">';
  }

  function sourceSwitchField(name, label, value, text) {
    return fieldHtml(label, '<label class="switch"><input type="checkbox" name="' + name + '"' +
      (value ? ' checked' : '') + '><span class="slider"></span><span class="switch-text">' + esc(text) + '</span></label>');
  }

  function sourceNumField(name, label, value, min, max, hint, className, attrs) {
    return fieldHtml(label,
      '<input type="number" name="' + name + '" step="1" min="' + min + '" max="' + max + '" value="' +
      esc(value === null || value === undefined ? '' : value) + '">', hint, className, attrs);
  }

  function sourceTextField(name, label, value, hint, placeholder, className, attrs) {
    return fieldHtml(label,
      '<input type="text" name="' + name + '" value="' +
      esc(value === null || value === undefined ? '' : value) + '"' +
      (placeholder ? ' placeholder="' + esc(placeholder) + '"' : '') + '>', hint, className, attrs);
  }

  function sourceAreaField(name, label, value, rows, hint, placeholder, className, attrs) {
    return fieldHtml(label,
      '<textarea name="' + name + '" rows="' + rows + '" spellcheck="false"' +
      (placeholder ? ' placeholder="' + esc(placeholder) + '"' : '') + '>' +
      esc(value === null || value === undefined ? '' : value) + '</textarea>', hint, className, attrs);
  }

  /* 根据 parser 动态显隐解析规则字段 */
  function syncSourceParserFields(root) {
    if (!root) return;
    var parserNode = root.querySelector('[name="parser"]');
    var parser = parserNode ? String(parserNode.value || 'regex') : 'regex';
    var visible = null;
    if (SOURCE_PARSER_FIELDS.hasOwnProperty(parser)) visible = SOURCE_PARSER_FIELDS[parser];
    $all('[data-parser-field]', root).forEach(function (node) {
      var fields = String(node.getAttribute('data-parser-field') || '').split(/\s+/);
      var show = !visible || fields.indexOf(parser) >= 0;
      node.classList.toggle('hidden', !show);
      if (!show) {
        node.classList.remove('has-error');
        var errorNode = node.querySelector('.field-error');
        if (errorNode) errorNode.textContent = '';
      }
    });
    var hintNode = root.querySelector('[data-parser-hint]');
    var meta = sourceParserMeta(parser);
    if (hintNode) hintNode.textContent = meta ? meta.hint : '';
  }

  function openSourceForm(source) {
    var editing = !!source;
    var builtin = editing && isBuiltinSource(source);
    var data = editing ? source : sourceDefaults();
    var urlsText = Array.isArray(data.urls) ? data.urls.join('\n') : (typeof data.urls === 'string' ? data.urls : '');
    var headersText = sourceJsonText(data.headers, '{}');
    var postJsonText = sourceJsonText(data.post_json, '');
    var followText = sourceJsonText(data.follow, '');
    var metadataText = sourceJsonText(data.metadata, '{}');
    var method = String(data.method || 'GET').toUpperCase() === 'POST' ? 'POST' : 'GET';
    var parser = SOURCE_PARSER_FIELDS.hasOwnProperty(String(data.parser || '')) ? String(data.parser) : 'regex';
    var readonly = editing ? ' disabled' : '';

    var html = '<div class="form">';
    if (builtin) {
      html += '<div class="form-tip">该源为「内置源」：v3.1 起全部字段均已配置化，可像自定义源一样修改 URL、请求头、解析规则等（仅名称固定）；保存后立即生效，随时可点「恢复默认」还原种子配置。</div>';
    }
    if (editing) {
      var metaParts = [builtin ? '内置源' : '自定义源'];
      if (data.seed_version) metaParts.push('种子版本 ' + data.seed_version);
      if (data.created_at) metaParts.push('创建于 ' + data.created_at);
      if (data.updated_at) metaParts.push('最近更新 ' + data.updated_at + (data.updated_by ? '（' + data.updated_by + '）' : ''));
      html += '<div class="form-meta">' + esc(metaParts.join(' · ')) + '</div>';
    }

    /* ---- 基本信息 ---- */
    html += sourceSectionStart('基本信息', '标识、展示与调度');
    html += fieldHtml('名称 / Name' + (editing ? '' : '<span class="req">*</span>'),
      '<input type="text" name="name" value="' + esc(editing ? data.name : '') + '"' + readonly +
      ' placeholder="字母开头，3-32 位字母/数字/下划线">',
      editing ? '名称创建后不可修改' : '需匹配 ^[A-Za-z][A-Za-z0-9_]{2,31}$，且不能与内置源重名');
    html += fieldHtml('展示名称 / Label<span class="req">*</span>',
      '<input type="text" name="label" maxlength="64" value="' + esc(data.label || '') + '">',
      '必填，最多 64 个字符');
    html += fieldHtml('分类', '<select name="category">' + SOURCE_CATEGORIES.map(function (name) {
      return '<option value="' + esc(name) + '"' + (data.category === name ? ' selected' : '') + '>' + esc(name) + '</option>';
    }).join('') + '</select>');
    html += sourceSwitchField('enabled', '启用状态', data.enabled, '启用');
    html += sourceAreaField('description', '描述', data.description || '', 2, '最多 512 个字符', '该抓取源的说明（可选）', 'span-2');
    html += sourceNumField('interval', '抓取间隔（分钟）', data.interval === undefined || data.interval === null ? 0 : data.interval,
      0, 10080, '0 = 跟随全局 FETCH_INTERVAL');
    html += sourceNumField('priority', '优先级', data.priority === undefined || data.priority === null ? 0 : data.priority,
      -100, 100, '调度排序用，-100 ~ 100，数值越大越优先');
    html += '</div></section>';

    /* ---- 请求配置 ---- */
    html += sourceSectionStart('请求配置', '请求方式、超时、请求头与 POST 体');
    html += fieldHtml('请求方式 / Method', '<select name="method">' +
      ['GET', 'POST'].map(function (value) {
        return '<option value="' + value + '"' + (method === value ? ' selected' : '') + '>' + value + '</option>';
      }).join('') + '</select>', 'POST 时会发送下方 post_json 请求体');
    html += sourceSwitchField('use_proxy', '使用上游代理', data.use_proxy, '拉取时走代理');
    html += sourceNumField('timeout', '请求超时（秒）', data.timeout === undefined || data.timeout === null ? 15 : data.timeout,
      3, 120, '后端允许范围 3 ~ 120 秒');
    html += fieldHtml('请求延迟（秒）',
      '<input type="number" name="delay" step="0.1" min="0" max="10" value="' +
      esc(data.delay === undefined || data.delay === null ? 0 : data.delay) + '">',
      '每次请求前的等待秒数，0 ~ 10（可带小数，用于规避反爬）');
    html += sourceSwitchField('verify_tls', '校验 TLS 证书', data.verify_tls, '校验证书');
    html += sourceTextField('encoding', '响应编码', data.encoding || '', '留空 = 自动探测（UTF-8 / 页面声明）', '如 gbk、utf-8');
    html += sourceAreaField('headers', '自定义请求头（JSON 对象）', headersText, 3,
      'JSON 对象，最多 20 个键；键与值都必须是字符串，禁止换行/空字符',
      '{\n  "User-Agent": "Mozilla/5.0"\n}', 'span-2');
    html += sourceAreaField('post_json', 'POST JSON 请求体', postJsonText, 3,
      'method=POST 时发送；支持 {offset} 占位（按 page_start + page_size*页码 计算）；留空表示不发送请求体',
      '{\n  "offset": "{offset}"\n}', 'span-2');
    html += '</div></section>';

    /* ---- 抓取地址 ---- */
    html += sourceSectionStart('抓取地址', 'URL、分页展开与二次请求');
    html += sourceAreaField('urls', '抓取 URL（每行一个，1~30 个）', urlsText, 4,
      '一行一个 http(s) 地址；可用 {page} 分页占位，按 pages 从 page_start 开始展开',
      'https://example.com/list/{page}', 'span-2');
    html += sourceNumField('pages', '分页数量', data.pages === undefined || data.pages === null ? 1 : data.pages,
      1, 50, '{page} 占位展开的页数，1 = 不分页');
    html += sourceNumField('page_start', '起始页码', data.page_start === undefined || data.page_start === null ? 1 : data.page_start,
      0, 1000, '分页起始值（0 也允许）');
    html += sourceNumField('page_size', '分页步长', data.page_size === undefined || data.page_size === null ? 0 : data.page_size,
      0, 1000, 'POST offset 计算用；0 = 直接使用页码');
    html += sourceAreaField('follow', '二次请求 / follow（JSON 对象）', followText, 3,
      '先从列表页按 link_regex 取出详情链接，再请求详情页（prefix 用于补全相对链接）；留空表示不启用',
      '{\n  "link_regex": "/detail/\\\\d+",\n  "prefix": "https://example.com"\n}', 'span-2');
    html += '</div></section>';

    /* ---- 解析规则 ---- */
    html += sourceSectionStart('解析规则', '按 parser 动态显示相关字段');
    html += fieldHtml('解析方式 / Parser', '<select name="parser">' + SOURCE_PARSERS.map(function (item) {
      return '<option value="' + esc(item.value) + '"' + (parser === item.value ? ' selected' : '') + '>' +
        esc(item.label) + '</option>';
    }).join('') + '</select>', '切换解析方式后，下方只显示该方式需要的字段');
    html += '<div class="form-note span-2" data-parser-hint></div>';
    html += sourceAreaField('regex', '提取正则 / Regex', data.regex || '', 3,
      'regex 必填；json_embed 用于提取 JSON 文本；base64_regex 用于提取 base64 串（有捕获组时取第 1 组）',
      '例如 \\d{1,3}(\\.\\d{1,3}){3}:\\d+', 'span-2', 'data-parser-field="regex json_embed base64_regex"');
    html += sourceTextField('json_path', 'JSON 路径 / json_path', data.json_path || '',
      '如 data.list；留空表示响应根节点', 'data.list', '', 'data-parser-field="json json_embed"');
    html += sourceTextField('json_ip_field', 'JSON IP 字段', data.json_ip_field || '',
      '默认 ip', 'ip', '', 'data-parser-field="json json_embed"');
    html += sourceTextField('json_port_field', 'JSON 端口字段', data.json_port_field || '',
      '默认 port；源只给 IP 时配合下方「默认端口」', 'port', '', 'data-parser-field="json json_embed"');
    html += sourceTextField('json_proxy_field', 'JSON 完整代理字段', data.json_proxy_field || '',
      '字段值直接是 ip:port 时使用，优先级高于 IP/端口字段；可留空', 'proxy', '', 'data-parser-field="json json_embed"');
    html += sourceTextField('xpath_rows', 'XPath 行选择器 / xpath_rows', data.xpath_rows || '',
      '如 //table//tr', '//table//tr', '', 'data-parser-field="xpath xpath_js"');
    html += sourceTextField('xpath_ip', 'XPath IP / xpath_ip', data.xpath_ip || '',
      '如 ./td[1]/text()；xpath_js 时指向包含 JS 的文本', './td[1]/text()', '', 'data-parser-field="xpath xpath_js"');
    html += sourceTextField('xpath_port', 'XPath 端口 / xpath_port', data.xpath_port || '',
      '如 ./td[2]/text()；可留空（源只给 IP 时用固定端口）', './td[2]/text()', '', 'data-parser-field="xpath xpath_js"');
    html += sourceNumField('default_port', '默认端口', data.default_port === undefined || data.default_port === null ? 0 : data.default_port,
      0, 65535, '源只提供 IP 时补上的固定端口，0 = 不补');
    html += '</div></section>';

    /* ---- 高级 ---- */
    html += sourceSectionStart('高级', '并发、保留上限与元数据映射');
    html += sourceNumField('concurrency', '单源并发', data.concurrency === undefined || data.concurrency === null ? 0 : data.concurrency,
      0, 20, '同时抓取该源 URL 的并发数，0 = 使用全局 FETCH_SOURCE_CONCURRENCY');
    html += sourceNumField('max_items', '单源保留上限', data.max_items === undefined || data.max_items === null ? 0 : data.max_items,
      0, 1000000, '该源单次最多保留的代理数，0 = 使用全局 FETCH_MAX_PROXIES_PER_SOURCE');
    html += fieldHtml('元数据映射（JSON 对象 / metadata）',
      '<textarea id="source-metadata" name="metadata" rows="3" spellcheck="false" placeholder="' +
      esc('{"anonymity_field":"anonymity","region_fields":["country","city"]}') + '">' +
      esc(metadataText) + '</textarea>',
      '用于 geonode / proxyscrape / proxifly 等自带 anonymity、country 字段的 JSON 源，可自动预填代理匿名额与地区；' +
      '支持 anonymity_field、anonymity_map、region_field、region_fields（最多 5 项，支持 geolocation.city 这类点号路径）、proxy_type_field，' +
      '留空或 {} 表示不启用',
      'span-2');
    html += '</div></section>';
    html += '</div>';

    var buttons = [{ label: '取消', className: 'btn-ghost', onClick: closeModal }];
    if (builtin) {
      buttons.push({
        label: '恢复默认',
        className: 'btn-danger-ghost',
        onClick: function (button) { resetSource(source.name, button); }
      });
    }
    buttons.push({
      label: editing ? '保存修改' : '创建抓取源',
      className: 'btn-primary',
      onClick: function (button) { submitSourceForm(button, source); }
    });

    openModal({
      title: editing
        ? (builtin ? '编辑内置抓取源 · ' : '编辑抓取源 · ') + (data.label || data.name)
        : '新增自定义抓取源',
      wide: true,
      body: html,
      buttons: buttons
    });

    var root = el('modal-body');
    if (root) {
      var parserNode = root.querySelector('[name="parser"]');
      if (parserNode) parserNode.addEventListener('change', function () { syncSourceParserFields(root); });
      syncSourceParserFields(root);
      /* 编辑内置源时名称只读，跳过 disabled 控件聚焦到第一个可编辑项 */
      setTimeout(function () {
        var firstEditable = root.querySelector('input:not(:disabled), select:not(:disabled), textarea:not(:disabled)');
        if (firstEditable && firstEditable.focus) firstEditable.focus();
      }, 40);
    }
  }

  /* v3.2 metadata 元数据映射校验：返回 { value, error }，error 为空表示合法 */
  function validateSourceMetadata(metadata) {
    if (metadata === null || metadata === undefined) return { value: {}, error: '' };
    if (typeof metadata !== 'object' || Array.isArray(metadata)) {
      return { value: null, error: 'metadata 必须为 JSON 对象' };
    }
    var keys = Object.keys(metadata);
    var unknown = keys.filter(function (key) { return SOURCE_METADATA_KEYS.indexOf(key) < 0; });
    if (unknown.length) {
      return { value: null, error: 'metadata 不支持字段：' + unknown.join('、') };
    }
    var textFields = ['anonymity_field', 'region_field', 'proxy_type_field'];
    for (var i = 0; i < textFields.length; i += 1) {
      var key = textFields[i];
      if (metadata[key] !== undefined && metadata[key] !== null && typeof metadata[key] !== 'string') {
        return { value: null, error: 'metadata.' + key + ' 必须是字符串' };
      }
    }
    var hasOwn = Object.prototype.hasOwnProperty;
    if (hasOwn.call(metadata, 'region_fields')) {
      if (!Array.isArray(metadata.region_fields) || metadata.region_fields.length > 5) {
        return { value: null, error: 'metadata.region_fields 必须是最多 5 项的数组' };
      }
    }
    if (hasOwn.call(metadata, 'anonymity_map')) {
      var mapping = metadata.anonymity_map;
      if (!mapping || typeof mapping !== 'object' || Array.isArray(mapping)) {
        return { value: null, error: 'metadata.anonymity_map 必须是对象' };
      }
    }
    return { value: metadata, error: '' };
  }

  /* 读取表单 → 提交载荷（校验规则与 handler/sourceHandler.py 对齐） */
  function collectSourcePayload(root, editing) {
    var errors = {};
    var payload = {};
    var getValue = function (name) {
      var node = root.querySelector('[name="' + name + '"]');
      return node ? String(node.value == null ? '' : node.value) : '';
    };
    var getChecked = function (name) {
      var node = root.querySelector('[name="' + name + '"]');
      return !!(node && node.checked);
    };
    var trim = function (value) { return value.trim(); };
    var readInt = function (name, label, min, max) {
      var raw = trim(getValue(name));
      if (!raw) { errors[name] = label + '不能为空'; return null; }
      var number = Number(raw);
      if (!isFinite(number) || Math.floor(number) !== number) {
        errors[name] = label + '必须为整数';
        return null;
      }
      if (number < min || number > max) {
        errors[name] = label + '需在 ' + min + ' ~ ' + max + ' 之间';
        return null;
      }
      return number;
    };

    if (!editing) {
      var name = trim(getValue('name'));
      if (!name) errors.name = '请输入名称';
      else if (!/^[A-Za-z][A-Za-z0-9_]{2,31}$/.test(name)) errors.name = '名称需字母开头，3-32 位字母/数字/下划线';
      else payload.name = name;
    }
    var label = trim(getValue('label'));
    if (!label) errors.label = '请输入展示名称';
    else if (label.length > 64) errors.label = '展示名称不能超过 64 个字符';
    else payload.label = label;

    var category = getValue('category') || '其他';
    if (SOURCE_CATEGORIES.indexOf(category) < 0) errors.category = '分类必须是：' + SOURCE_CATEGORIES.join('/');
    else payload.category = category;

    var description = trim(getValue('description'));
    if (description.length > 512) errors.description = '描述不能超过 512 个字符';
    else payload.description = description;

    payload.enabled = getChecked('enabled');
    payload.interval = readInt('interval', '抓取间隔', 0, 10080);
    payload.priority = readInt('priority', '优先级', -100, 100);

    var method = String(getValue('method') || 'GET').toUpperCase();
    if (method !== 'GET' && method !== 'POST') errors.method = '仅支持 GET / POST';
    else payload.method = method;
    payload.use_proxy = getChecked('use_proxy');
    payload.timeout = readInt('timeout', '请求超时', 3, 120);
    var delayRaw = trim(getValue('delay'));
    if (delayRaw === '') {
      payload.delay = 0;
    } else {
      var delayNumber = Number(delayRaw);
      if (!isFinite(delayNumber) || delayNumber < 0 || delayNumber > 10) {
        errors.delay = '请求延迟需在 0 ~ 10 秒之间';
      } else {
        payload.delay = Math.round(delayNumber * 100) / 100;
      }
    }
    payload.verify_tls = getChecked('verify_tls');
    payload.encoding = trim(getValue('encoding'));
    if (payload.encoding.length > 500) errors.encoding = '响应编码不能超过 500 个字符';

    var headersRaw = trim(getValue('headers')) || '{}';
    try {
      var headers = JSON.parse(headersRaw);
      if (!headers || typeof headers !== 'object' || Array.isArray(headers)) {
        errors.headers = '请求头必须为 JSON 对象';
      } else {
        var headerKeys = Object.keys(headers);
        if (headerKeys.length > 20) {
          errors.headers = '自定义请求头不能超过 20 个';
        } else {
          var headerError = '';
          headerKeys.forEach(function (key) {
            var headerValue = headers[key];
            if (typeof headerValue !== 'string') headerError = '请求头的键和值都必须是字符串';
            else if (/[\r\n\0]/.test(key + headerValue)) headerError = '请求头不能包含换行/空字符';
          });
          if (headerError) errors.headers = headerError;
          else payload.headers = headers;
        }
      }
    } catch (err) {
      errors.headers = '请求头 JSON 解析失败：' + err.message;
    }

    var postRaw = trim(getValue('post_json'));
    if (!postRaw) {
      payload.post_json = null;
    } else {
      try {
        var postJson = JSON.parse(postRaw);
        if (!postJson || typeof postJson !== 'object' || Array.isArray(postJson)) errors.post_json = 'POST 请求体必须为 JSON 对象';
        else payload.post_json = postJson;
      } catch (err) {
        errors.post_json = 'POST 请求体 JSON 解析失败：' + err.message;
      }
    }

    var urls = getValue('urls').split(/\r?\n/).map(trim).filter(Boolean);
    if (!urls.length) errors.urls = '至少填写 1 个抓取 URL';
    else if (urls.length > 30) errors.urls = '最多填写 30 个抓取 URL';
    else if (urls.some(function (line) { return !/^https?:\/\/\S+$/i.test(line); })) {
      errors.urls = 'URL 必须以 http:// 或 https:// 开头';
    } else payload.urls = urls;

    payload.pages = readInt('pages', '分页数量', 1, 50);
    payload.page_start = readInt('page_start', '起始页码', 0, 1000);
    payload.page_size = readInt('page_size', '分页步长', 0, 1000);

    var followRaw = trim(getValue('follow'));
    if (!followRaw) {
      payload.follow = null;
    } else {
      try {
        var follow = JSON.parse(followRaw);
        if (!follow || typeof follow !== 'object' || Array.isArray(follow)) {
          errors.follow = 'follow 必须为 JSON 对象或留空';
        } else if (!follow.link_regex) {
          errors.follow = 'follow.link_regex 不能为空';
        } else {
          payload.follow = {
            link_regex: String(follow.link_regex),
            prefix: follow.prefix === undefined || follow.prefix === null ? '' : String(follow.prefix)
          };
        }
      } catch (err) {
        errors.follow = 'follow JSON 解析失败：' + err.message;
      }
    }

    var parser = getValue('parser') || 'regex';
    if (!SOURCE_PARSER_FIELDS.hasOwnProperty(parser)) errors.parser = '未知的解析方式：' + parser;
    else payload.parser = parser;

    payload.regex = getValue('regex');
    if (payload.regex.length > 500) errors.regex = '正则表达式不能超过 500 个字符';
    if ((parser === 'regex' || parser === 'json_embed') && !payload.regex) {
      errors.regex = parser === 'json_embed' ? 'json_embed 解析必须填写提取 JSON 的正则' : '正则解析必须填写正则表达式';
    }
    payload.json_path = trim(getValue('json_path'));
    payload.json_ip_field = trim(getValue('json_ip_field'));
    payload.json_port_field = trim(getValue('json_port_field'));
    payload.json_proxy_field = trim(getValue('json_proxy_field'));
    payload.xpath_rows = trim(getValue('xpath_rows'));
    payload.xpath_ip = trim(getValue('xpath_ip'));
    payload.xpath_port = trim(getValue('xpath_port'));
    ['json_path', 'json_ip_field', 'json_port_field', 'json_proxy_field',
      'xpath_rows', 'xpath_ip', 'xpath_port'].forEach(function (field) {
      if (payload[field].length > 500 && !errors[field]) errors[field] = field + ' 不能超过 500 个字符';
    });
    if (parser === 'xpath' || parser === 'xpath_js') {
      if (!payload.xpath_rows && !errors.xpath_rows) errors.xpath_rows = 'XPath 解析必须填写行选择器';
      if (!payload.xpath_ip && !errors.xpath_ip) errors.xpath_ip = 'XPath 解析必须填写 IP 选择器';
    }

    payload.default_port = readInt('default_port', '默认端口', 0, 65535);
    payload.concurrency = readInt('concurrency', '单源并发', 0, 20);
    payload.max_items = readInt('max_items', '单源保留上限', 0, 1000000);

    var metadataRaw = trim(getValue('metadata')) || '{}';
    try {
      var metadataParsed = JSON.parse(metadataRaw);
      var metadataResult = validateSourceMetadata(metadataParsed);
      if (metadataResult.error) errors.metadata = metadataResult.error;
      else payload.metadata = metadataResult.value;
    } catch (err) {
      errors.metadata = 'metadata JSON 解析失败：' + err.message;
    }
    return { payload: payload, errors: errors };
  }

  async function submitSourceForm(button, source) {
    var root = el('modal-body');
    if (!root) return;
    var editing = !!source;
    clearFormErrors(root);
    var collected = collectSourcePayload(root, editing);
    if (Object.keys(collected.errors).length) {
      applyFormErrors(root, collected.errors);
      toast('请检查表单填写', 'warning');
      return;
    }
    setBtnLoading(button, true);
    try {
      var result;
      if (editing) {
        result = await api('/sources/' + encodeURIComponent(source.name), {
          method: 'PUT', body: collected.payload, silent: true
        });
      } else {
        result = await api('/sources', { method: 'POST', body: collected.payload, silent: true });
      }
      closeModal();
      toast(result.message || '已保存', 'success');
      await loadSources();
    } catch (err) {
      if (err && err.status === 401) return;
      if (err && err.payload && err.payload.details && typeof err.payload.details === 'object') {
        Object.keys(err.payload.details).forEach(function (key) {
          markFieldError(root, key, String(err.payload.details[key]));
        });
        var firstError = root.querySelector('.field.has-error');
        if (firstError && firstError.scrollIntoView) firstError.scrollIntoView({ block: 'nearest' });
      }
      toast((err && err.message) || '保存失败', 'error');
    } finally {
      setBtnLoading(button, false);
    }
  }

  function onSourceTableClick(event) {
    var button = event.target.closest ? event.target.closest('button[data-action]') : null;
    if (!button || button.disabled) return;
    var row = button.closest('tr');
    var name = row ? row.getAttribute('data-name') : '';
    if (!name) return;
    var action = button.getAttribute('data-action');
    if (action === 'fetch') fetchSourceNow(name, button);
    else if (action === 'test') testSource(name, button);
    else if (action === 'edit') openSourceForm(findSource(name));
    else if (action === 'reset') resetSource(name, button);
    else if (action === 'delete') deleteSource(name);
    else if (action === 'history') openSourceHistory(name);
  }

  function onSourceTableChange(event) {
    var input = event.target;
    if (!input || input.getAttribute('data-action') !== 'toggle') return;
    var row = input.closest ? input.closest('tr') : null;
    var name = row ? row.getAttribute('data-name') : '';
    if (!name) return;
    toggleSource(name, input.checked, input);
  }

  /* ==================== 实时配置页 ==================== */

  function enterConfig() {
    if (state.config) renderConfig();
    else loadConfig();
  }

  function leaveConfig() {
    /* 保留未保存的修改，不清理 */
  }

  async function loadConfig() {
    var box = el('config-groups');
    if (box && !state.config) box.innerHTML = '<div class="loading-block">配置加载中</div>';
    try {
      var result = await api('/config', { silent: true });
      state.config = result.data || {};
      state.configDirty = new Map();
      renderConfig();
    } catch (err) {
      if (err && err.status === 401) return;
      if (!state.config) {
        if (box) box.innerHTML = placeholderHtml('配置加载失败：' + (err.message || '未知错误'), true);
        toast('配置加载失败：' + (err.message || '未知错误'), 'error');
      }
    }
  }

  function renderConfig() {
    var box = el('config-groups');
    if (!box) return;
    var data = state.config || {};
    var groups = Array.isArray(data.groups) ? data.groups : [];
    var meta = el('config-meta');
    if (meta) meta.textContent = '更新于 ' + fmtTime(data.updated_at) + ' · 操作者 ' + dash(data.updated_by);
    if (!groups.length) {
      box.innerHTML = placeholderHtml('暂无配置项');
      updateConfigSaveButton();
      return;
    }
    box.innerHTML = groups.map(function (group) {
      var items = Array.isArray(group.items) ? group.items : [];
      return '<section class="card config-group">' +
        '<div class="card-head"><div class="config-group-title"><h3>' + esc(dash(group.label || group.group)) + '</h3>' +
        '<span class="count">' + items.length + ' 项</span></div>' +
        '<span class="card-sub">' + esc(dash(group.group)) + '</span></div>' +
        '<div class="config-group-body">' + items.map(configItemHtml).join('') + '</div></section>';
    }).join('');
    updateConfigSaveButton();
  }

  function configDefaultText(item) {
    var value = item.default;
    if (item.type === 'password') return '******';
    if (item.type === 'bool') return value ? '开启' : '关闭';
    if (item.type === 'json') {
      try { return JSON.stringify(value); } catch (err) { return '--'; }
    }
    if (value === null || value === undefined || value === '') return '--';
    return String(value);
  }

  function configControlHtml(item) {
    var key = esc(item.key);
    var nameAttr = 'data-config-input="' + key + '"';
    var disabled = item.editable === false ? ' disabled' : '';
    var type = item.type || 'string';
    var value = item.value;
    if (type === 'bool') {
      return '<label class="switch"><input type="checkbox" ' + nameAttr + (value ? ' checked' : '') + disabled +
        '><span class="slider"></span><span class="switch-text">' + (value ? '开启' : '关闭') + '</span></label>';
    }
    if (type === 'select') {
      var options = Array.isArray(item.options) ? item.options : [];
      return '<select ' + nameAttr + disabled + '>' + options.map(function (option) {
        var optionValue = option && typeof option === 'object' ? option.value : option;
        var optionLabel = option && typeof option === 'object'
          ? (option.label === undefined ? option.value : option.label)
          : option;
        return '<option value="' + esc(optionValue) + '"' +
          (String(optionValue) === String(value) ? ' selected' : '') + '>' + esc(optionLabel) + '</option>';
      }).join('') + '</select>';
    }
    if (type === 'int' || type === 'float') {
      var attrs = type === 'int' ? ' step="1"' : ' step="any"';
      if (item.min !== null && item.min !== undefined) attrs += ' min="' + esc(item.min) + '"';
      if (item.max !== null && item.max !== undefined) attrs += ' max="' + esc(item.max) + '"';
      return '<div class="input-with-unit"><input type="number" ' + nameAttr + attrs + ' value="' +
        esc(value === null || value === undefined ? '' : value) + '"' + disabled + '>' +
        (item.unit ? '<span class="unit">' + esc(item.unit) + '</span>' : '') + '</div>';
    }
    if (type === 'json') {
      var text = '';
      try { text = JSON.stringify(value === undefined ? null : value, null, 2); } catch (err) { text = ''; }
      return '<textarea rows="4" spellcheck="false" ' + nameAttr + disabled + '>' + esc(text) + '</textarea>';
    }
    if (type === 'password') {
      return '<input type="password" autocomplete="new-password" ' + nameAttr +
        ' placeholder="保持原值不修改（当前值已隐藏）"' + disabled + '>';
    }
    return '<input type="text" ' + nameAttr + ' value="' +
      esc(value === null || value === undefined ? '' : value) + '"' + disabled + '>';
  }

  function configItemHtml(item) {
    var key = item.key;
    var badges = [];
    if (item.restart_required) badges.push('<span class="badge badge-warn">需重启生效</span>');
    if (item.editable === false) badges.push('<span class="badge badge-muted">只读</span>');
    if (item.type) badges.push('<span class="badge badge-type">' + esc(item.type) + '</span>');
    var resetDisabled = item.editable === false ? ' disabled' : '';
    return '<div class="config-item" data-key="' + esc(key) + '">' +
      '<div class="config-head"><div>' +
      '<div class="config-title"><span>' + esc(dash(item.label || key)) + '</span>' +
      '<span class="config-key">' + esc(key) + '</span>' +
      '<span class="config-dirty-flag">已修改</span></div>' +
      '<div class="config-desc">' + esc(dash(item.description || '')) + '</div>' +
      '</div><div class="config-badges">' + badges.join('') + '</div></div>' +
      '<div class="config-control">' + configControlHtml(item) + '</div>' +
      '<div class="config-foot"><span>默认值 <code>' + esc(configDefaultText(item)) + '</code></span>' +
      '<span>' + (item.restart_required ? '写入配置后需重启进程生效' : '保存后立即生效') + '</span>' +
      '<button type="button" class="btn btn-xs btn-ghost config-reset" data-config-reset="' + esc(key) + '"' +
      resetDisabled + '>恢复默认</button></div>' +
      '<div class="config-error"></div>' +
      '</div>';
  }

  function findConfigItem(key) {
    var groups = (state.config && Array.isArray(state.config.groups)) ? state.config.groups : [];
    for (var i = 0; i < groups.length; i += 1) {
      var items = Array.isArray(groups[i].items) ? groups[i].items : [];
      for (var j = 0; j < items.length; j += 1) {
        if (items[j] && items[j].key === key) return items[j];
      }
    }
    return null;
  }

  function findConfigItemNode(key) {
    var nodes = $all('#config-groups .config-item');
    for (var i = 0; i < nodes.length; i += 1) {
      if (nodes[i].getAttribute('data-key') === key) return nodes[i];
    }
    return null;
  }

  function updateConfigSaveButton() {
    var button = el('btn-config-save');
    if (!button) return;
    var count = state.configDirty.size;
    button.textContent = count ? '保存修改 (' + count + ')' : '保存修改';
    button.disabled = count === 0;
  }

  function updateConfigItemState(key, valid, message, node) {
    var itemNode = node && node.closest ? node.closest('.config-item') : null;
    if (!itemNode) itemNode = findConfigItemNode(key);
    if (!itemNode) return;
    var dirty = state.configDirty.has(key);
    itemNode.classList.toggle('is-dirty', dirty);
    var hasError = dirty && !valid;
    itemNode.classList.toggle('has-error', hasError);
    var errorNode = itemNode.querySelector('.config-error');
    if (errorNode) errorNode.textContent = hasError ? message : '';
  }

  function setConfigDirty(key, value, valid, message, node) {
    var item = findConfigItem(key);
    if (!item) return;
    var unchanged = false;
    if (valid && value !== undefined && item.type !== 'password') {
      if (item.type === 'json') unchanged = JSON.stringify(value) === JSON.stringify(item.value === undefined ? null : item.value);
      else if (item.type === 'bool') unchanged = !!value === !!item.value;
      else if (item.type === 'int' || item.type === 'float') unchanged = Number(value) === Number(item.value);
      else unchanged = String(value) === String(item.value);
    }
    if (unchanged) state.configDirty.delete(key);
    else state.configDirty.set(key, { value: value, valid: valid, error: message || '' });
    updateConfigItemState(key, valid, message, node);
    updateConfigSaveButton();
  }

  function onConfigInput(target) {
    var key = target.getAttribute('data-config-input');
    if (!key) return;
    var item = findConfigItem(key);
    if (!item) return;
    var type = item.type || 'string';
    var value;
    var valid = true;
    var message = '';
    if (type === 'bool') {
      value = !!target.checked;
      var switchText = target.parentNode ? target.parentNode.querySelector('.switch-text') : null;
      if (switchText) switchText.textContent = value ? '开启' : '关闭';
    } else if (type === 'int' || type === 'float') {
      var raw = String(target.value || '').trim();
      if (raw === '') {
        valid = false;
        message = '不能为空';
      } else {
        var number = Number(raw);
        if (!isFinite(number)) { valid = false; message = '请输入有效数字'; }
        else if (type === 'int' && !Number.isInteger(number)) { valid = false; message = '必须为整数'; }
        else if (item.min !== null && item.min !== undefined && number < Number(item.min)) { valid = false; message = '不能小于 ' + item.min; }
        else if (item.max !== null && item.max !== undefined && number > Number(item.max)) { valid = false; message = '不能大于 ' + item.max; }
        else value = number;
      }
    } else if (type === 'json') {
      var jsonRaw = String(target.value || '').trim();
      if (!jsonRaw) {
        valid = false;
        message = '不能为空';
      } else {
        try { value = JSON.parse(jsonRaw); }
        catch (err) { valid = false; message = 'JSON 解析失败：' + err.message; }
      }
    } else if (type === 'password') {
      var passwordRaw = String(target.value || '');
      if (!passwordRaw) {
        setConfigDirty(key, undefined, true, '', target);
        return;
      }
      value = passwordRaw;
    } else {
      value = String(target.value || '');
    }
    setConfigDirty(key, value, valid, message, target);
  }

  async function saveConfig(button) {
    if (!state.configDirty.size) {
      toast('没有需要保存的修改', 'info');
      return;
    }
    var invalidKeys = [];
    state.configDirty.forEach(function (entry, key) {
      if (!entry.valid) invalidKeys.push(key);
    });
    if (invalidKeys.length) {
      toast('存在 ' + invalidKeys.length + ' 项校验未通过，请先修正', 'warning');
      var firstInvalid = $all('#config-groups .config-item.has-error')[0];
      if (firstInvalid && firstInvalid.scrollIntoView) firstInvalid.scrollIntoView({ block: 'nearest' });
      return;
    }
    var values = {};
    state.configDirty.forEach(function (entry, key) { values[key] = entry.value; });
    setBtnLoading(button, true);
    try {
      var result = await api('/config', { method: 'PUT', body: { values: values }, silent: true });
      toast(result.message || '配置已保存并生效', 'success');
      var restartRequired = result.data && Array.isArray(result.data.restart_required) ? result.data.restart_required : [];
      if (restartRequired.length) {
        toast('以下配置需重启后生效：' + restartRequired.join('、'), 'warning', 6000);
      }
      state.configDirty = new Map();
      await loadConfig();
      if (state.route === 'dashboard') loadOverview();
      if (state.route === 'logs') loadLogs();
    } catch (err) {
      if (err && err.status === 401) return;
      if (err && err.payload && err.payload.code === 'invalid_config' && err.payload.details) {
        var details = err.payload.details;
        Object.keys(details).forEach(function (key) {
          var itemNode = findConfigItemNode(key);
          if (!itemNode) return;
          itemNode.classList.add('has-error');
          var errorNode = itemNode.querySelector('.config-error');
          if (errorNode) errorNode.textContent = String(details[key]);
        });
      }
      toast((err && err.message) || '配置保存失败', 'error');
    } finally {
      setBtnLoading(button, false);
    }
  }

  async function resetConfig(keys, triggerButton) {
    var keyList = Array.isArray(keys) ? keys.filter(Boolean) : [];
    var isAll = keyList.length === 0;
    var confirmed = await confirmDialog({
      title: isAll ? '恢复全部默认值' : '恢复默认值',
      message: isAll
        ? '确定将所有配置项恢复为默认值吗？未保存的修改将丢失。'
        : '确定将「' + keyList.join('、') + '」恢复为默认值吗？未保存的修改将丢失。',
      confirmText: '恢复默认',
      danger: true
    });
    if (!confirmed) return;
    setBtnLoading(triggerButton, true);
    try {
      var result = await api('/config/reset', {
        method: 'POST',
        body: isAll ? {} : { keys: keyList },
        silent: true
      });
      toast(result.message || '已恢复默认值', 'success');
      state.configDirty = new Map();
      await loadConfig();
    } catch (err) {
      if (err && err.status !== 401) toast((err && err.message) || '恢复默认失败', 'error');
    } finally {
      setBtnLoading(triggerButton, false);
    }
  }

  function onConfigGroupsClick(event) {
    var button = event.target.closest ? event.target.closest('[data-config-reset]') : null;
    if (!button) return;
    var key = button.getAttribute('data-config-reset');
    if (key) resetConfig([key], button);
  }

  function onConfigGroupsInput(event) {
    var target = event.target;
    if (!target || !target.getAttribute) return;
    if (!target.getAttribute('data-config-input')) return;
    onConfigInput(target);
  }

  /* ==================== 代理浏览页 ==================== */

  function enterProxies() {
    syncProxyControls();
    if (!state.sources) {
      /* 来源列需要抓取源 label 映射；失败静默，不阻塞代理表格 */
      loadSources({ quiet: true }).then(function () {
        if (state.proxies.data) renderProxyTable();
      }).catch(function () {});
    }
    loadProxies();
  }

  function leaveProxies() {
    /* 无轮询任务 */
  }

  function proxyFiltersFromDom() {
    var typeNode = el('proxy-type-filter');
    var anonNode = el('proxy-anon-filter');
    var regionNode = el('proxy-region');
    var qNode = el('proxy-q');
    return {
      type: typeNode ? String(typeNode.value || '') : '',
      anonymous: anonNode ? String(anonNode.value || '') : '',
      region: regionNode ? String(regionNode.value || '').trim() : '',
      q: qNode ? String(qNode.value || '').trim() : ''
    };
  }

  function syncProxyControls() {
    var p = state.proxies;
    var typeNode = el('proxy-type-filter');
    if (typeNode) typeNode.value = p.filters.type || '';
    var anonNode = el('proxy-anon-filter');
    if (anonNode) anonNode.value = p.filters.anonymous === null || p.filters.anonymous === undefined ? '' : String(p.filters.anonymous);
    var regionNode = el('proxy-region');
    if (regionNode) regionNode.value = p.filters.region || '';
    var qNode = el('proxy-q');
    if (qNode) qNode.value = p.filters.q || '';
    var sizeNode = el('proxy-page-size');
    if (sizeNode) sizeNode.value = String(p.page_size);
  }

  async function loadProxies() {
    var p = state.proxies;
    var tbody = el('proxy-tbody');
    if (tbody && !p.data) tbody.innerHTML = loadingRow(10);
    p.loading = true;
    try {
      var query = { page: p.page, page_size: p.page_size, sort: p.sort, order: p.order };
      if (p.filters.type) query.type = p.filters.type;
      if (p.filters.region) query.region = p.filters.region;
      if (p.filters.anonymous !== '' && p.filters.anonymous !== null && p.filters.anonymous !== undefined) {
        query.anonymous = p.filters.anonymous;
      }
      if (p.filters.q) query.q = p.filters.q;
      var result = await api('/proxies', { query: query, silent: true });
      p.data = result.data || {};
      renderProxyTable();
      renderProxyPager();
    } catch (err) {
      if (err && err.status === 401) return;
      if (!p.data) {
        if (tbody) tbody.innerHTML = emptyRow(10, '代理列表加载失败：' + (err.message || '未知错误'));
        toast('代理列表加载失败：' + (err.message || '未知错误'), 'error');
      }
    } finally {
      p.loading = false;
    }
  }

  /* 抓取源 name -> label 映射（label 为空回退 name） */
  function buildSourceLabelMap() {
    var map = {};
    var list = (state.sources && Array.isArray(state.sources.sources)) ? state.sources.sources : [];
    list.forEach(function (item) {
      if (!item || !item.name) return;
      map[String(item.name)] = item.label ? String(item.label) : String(item.name);
    });
    return map;
  }

  /* 来源列：显示抓取源 label（多个用 " / " 连接），title 保留原始名称列表 */
  function proxySourceCell(source, labelMap) {
    labelMap = labelMap || {};
    var names = [];
    if (Array.isArray(source)) {
      source.forEach(function (item) {
        if (item === null || item === undefined) return;
        var text = String(item).trim();
        if (text) names.push(text);
      });
    } else if (source !== null && source !== undefined) {
      String(source).split('/').forEach(function (item) {
        var text = item.trim();
        if (text) names.push(text);
      });
    }
    if (!names.length) return '<td class="proxy-source-cell">--</td>';
    var labels = names.map(function (name) { return labelMap[name] || name; });
    var fullText = names.join(' / ');
    return '<td class="proxy-source-cell" title="' + esc(fullText) + '">' +
      '<span class="proxy-source-text" title="' + esc(fullText) + '">' + esc(labels.join(' / ')) + '</span></td>';
  }

  function proxyRowHtml(item, labelMap) {
    item = item || {};
    var proxy = dash(item.proxy);
    var statusHtml;
    if (item.last_status === true) statusHtml = '<span class="pill ok">可用</span>';
    else if (item.last_status === false) statusHtml = '<span class="pill bad">失效</span>';
    else statusHtml = '<span class="pill muted">--</span>';
    return '<tr>' +
      '<td><span class="mono">' + esc(proxy) + '</span></td>' +
      '<td>' + esc(proxyTypeText(item.proxy_type)) + '</td>' +
      '<td>' + esc(dash(item.region)) + '</td>' +
      '<td>' + esc(anonLabel(item.anonymous)) + '</td>' +
      proxySourceCell(item.source, labelMap) +
      '<td class="nowrap">' + fmtNum(item.fail_count) + '</td>' +
      '<td class="nowrap">' + fmtNum(item.check_count) + '</td>' +
      '<td>' + statusHtml + '</td>' +
      '<td class="nowrap">' + esc(fmtTime(item.last_time)) + '</td>' +
      '<td class="col-actions"><div class="table-actions">' +
      '<button type="button" class="btn btn-xs" data-action="test" data-proxy="' + esc(proxy) + '">检测</button>' +
      '<button type="button" class="btn btn-xs btn-danger-ghost" data-action="delete" data-proxy="' + esc(proxy) + '">删除</button>' +
      '</div></td></tr>';
  }

  function renderProxyTable() {
    var tbody = el('proxy-tbody');
    if (!tbody) return;
    var data = state.proxies.data || {};
    var items = Array.isArray(data.items) ? data.items : [];
    var totalNode = el('proxy-total');
    if (totalNode) {
      totalNode.textContent = '共 ' + fmtNum(data.total) + ' 个代理 · 第 ' + fmtNum(data.page) + ' / ' + fmtNum(data.pages) +
        ' 页 · 每页 ' + fmtNum(data.page_size || state.proxies.page_size) + ' 条';
    }
    updateProxySortIndicators();
    if (!items.length) {
      tbody.innerHTML = emptyRow(10, '暂无代理数据');
      return;
    }
    var labelMap = buildSourceLabelMap();
    tbody.innerHTML = items.map(function (item) { return proxyRowHtml(item, labelMap); }).join('');
  }

  function pageBtnHtml(pageNumber, current) {
    return '<button type="button" class="page-btn' + (pageNumber === current ? ' active' : '') +
      '" data-page="' + pageNumber + '">' + pageNumber + '</button>';
  }

  function renderProxyPager() {
    var pager = el('proxy-pager');
    if (!pager) return;
    var data = state.proxies.data || {};
    var page = Math.max(1, toNum(data.page) || 1);
    var pages = Math.max(1, toNum(data.pages) || 1);
    var total = toNum(data.total) || 0;
    var buttons = [];
    buttons.push('<button type="button" class="page-btn" data-page="' + (page - 1) + '"' + (page <= 1 ? ' disabled' : '') + '>上一页</button>');
    var windowSize = 5;
    var start = Math.max(1, page - Math.floor(windowSize / 2));
    var end = Math.min(pages, start + windowSize - 1);
    if (end - start + 1 < windowSize) start = Math.max(1, end - windowSize + 1);
    if (start > 1) {
      buttons.push(pageBtnHtml(1, page));
      if (start > 2) buttons.push('<span class="page-ellipsis">…</span>');
    }
    for (var i = start; i <= end; i += 1) buttons.push(pageBtnHtml(i, page));
    if (end < pages) {
      if (end < pages - 1) buttons.push('<span class="page-ellipsis">…</span>');
      buttons.push(pageBtnHtml(pages, page));
    }
    buttons.push('<button type="button" class="page-btn" data-page="' + (page + 1) + '"' + (page >= pages ? ' disabled' : '') + '>下一页</button>');
    pager.innerHTML = '<span class="pager-info">共 ' + fmtNum(total) + ' 条 · 第 ' + fmtNum(page) + ' / ' + fmtNum(pages) + ' 页</span>' +
      '<div class="pager-pages">' + buttons.join('') + '</div>';
  }

  function updateProxySortIndicators() {
    var p = state.proxies;
    $all('#proxy-table th.sortable').forEach(function (th) {
      th.classList.remove('sort-asc', 'sort-desc');
      var arrow = th.querySelector('.sort-arrow');
      if (th.getAttribute('data-sort') === p.sort) {
        th.classList.add(p.order === 'asc' ? 'sort-asc' : 'sort-desc');
        if (arrow) arrow.textContent = p.order === 'asc' ? '↑' : '↓';
      } else if (arrow) {
        arrow.textContent = '↕';
      }
    });
  }

  function applyProxyFilters() {
    state.proxies.filters = proxyFiltersFromDom();
    state.proxies.page = 1;
    loadProxies();
  }

  function resetProxyFilters() {
    state.proxies.filters = { type: '', region: '', anonymous: '', q: '' };
    state.proxies.page = 1;
    state.proxies.sort = 'last_time';
    state.proxies.order = 'desc';
    syncProxyControls();
    loadProxies();
  }

  function onProxySort(event) {
    var th = event.target.closest ? event.target.closest('th[data-sort]') : null;
    if (!th) return;
    var sort = th.getAttribute('data-sort');
    var p = state.proxies;
    if (p.sort === sort) p.order = p.order === 'asc' ? 'desc' : 'asc';
    else {
      p.sort = sort;
      p.order = sort === 'last_time' ? 'desc' : 'asc';
    }
    p.page = 1;
    loadProxies();
  }

  async function testProxy(proxy, button) {
    setBtnLoading(button, true);
    try {
      var result = await api('/proxies/test', { method: 'POST', body: { proxy: proxy }, silent: true });
      var data = result.data || {};
      var valid = data.valid === true;
      var rows = [
        ['代理', '<span class="mono">' + esc(dash(data.proxy || proxy)) + '</span>'],
        ['结果', valid ? '<span class="pill ok">可用</span>' : '<span class="pill bad">不可用</span>'],
        ['类型', esc(proxyTypeText(data.proxy_type))],
        ['匿名', esc(anonLabel(data.anonymous))],
        ['地区', esc(dash(data.region))],
        ['延迟', isNum(data.latency_ms) ? fmtNum(data.latency_ms) + ' ms' : '--'],
        ['错误', data.error ? esc(data.error) : '--']
      ];
      openModal({
        title: '代理检测 · ' + proxy,
        narrow: true,
        body: '<div class="detail-list">' + rows.map(function (row) {
          return '<div class="detail-row"><span class="detail-label">' + esc(row[0]) + '</span>' +
            '<span class="detail-value">' + row[1] + '</span></div>';
        }).join('') + '</div>',
        buttons: [{ label: '关闭', className: 'btn-primary', onClick: closeModal }]
      });
      toast(valid ? '检测通过：' + proxy : '检测失败：' + proxy, valid ? 'success' : 'error', 4000);
      loadProxies();
      if (state.route === 'dashboard') loadOverview();
    } catch (err) {
      if (err && err.status !== 401) toast((err && err.message) || '检测失败', 'error');
    } finally {
      setBtnLoading(button, false);
    }
  }

  async function deleteProxy(proxy) {
    var confirmed = await confirmDialog({
      title: '删除代理',
      message: '确定从代理池中删除 ' + proxy + ' 吗？',
      confirmText: '删除',
      danger: true
    });
    if (!confirmed) return;
    try {
      var result = await api('/proxies/' + encodeURIComponent(proxy), { method: 'DELETE', silent: true });
      toast(result.message || '已删除', 'success');
      loadProxies();
    } catch (err) {
      if (err && err.status !== 401) toast((err && err.message) || '删除失败', 'error');
    }
  }

  async function clearProxyPool() {
    var confirmed = await confirmTyped({
      title: '清空代理池',
      message: '该操作会删除代理池内的全部代理，且不可恢复。',
      word: 'CLEAR',
      confirmText: '清空代理池',
      danger: true
    });
    if (!confirmed) return;
    var button = el('btn-proxy-clear');
    setBtnLoading(button, true);
    try {
      var result = await api('/proxies/clear', { method: 'POST', body: { confirm: 'CLEAR' }, silent: true });
      toast(result.message || '代理池已清空', 'success');
      state.proxies.page = 1;
      loadProxies();
      if (state.route === 'dashboard') loadOverview();
    } catch (err) {
      if (err && err.status !== 401) toast((err && err.message) || '清空失败', 'error');
    } finally {
      setBtnLoading(button, false);
    }
  }

  function proxyExportQuery(format) {
    var query = { format: format };
    var filters = state.proxies.filters;
    if (filters.type) query.type = filters.type;
    if (filters.region) query.region = filters.region;
    if (filters.anonymous !== '' && filters.anonymous !== null && filters.anonymous !== undefined) {
      query.anonymous = filters.anonymous;
    }
    return query;
  }

  async function exportProxies(format, button) {
    setBtnLoading(button, true);
    try {
      var response = await fetch(API_BASE + '/proxies/export' + qs(proxyExportQuery(format)), {
        credentials: 'same-origin',
        cache: 'no-store'
      });
      if (!response.ok) {
        var message = '导出失败（HTTP ' + response.status + '）';
        try {
          var payload = await response.json();
          if (payload && payload.error) message = payload.error;
        } catch (err) { /* 非 JSON 响应 */ }
        if (response.status === 401) handleUnauthorized();
        throw new ApiError(message, response.status, null);
      }
      var blob = await response.blob();
      var filename = 'proxies_' + nowStamp() + '.' + (format === 'txt' ? 'txt' : 'csv');
      if (window.navigator && window.navigator.msSaveOrOpenBlob) {
        window.navigator.msSaveOrOpenBlob(blob, filename);
      } else {
        var url = URL.createObjectURL(blob);
        var link = document.createElement('a');
        link.href = url;
        link.download = filename;
        document.body.appendChild(link);
        link.click();
        setTimeout(function () {
          URL.revokeObjectURL(url);
          if (link.parentNode) link.parentNode.removeChild(link);
        }, 1500);
      }
      toast('已开始下载 ' + filename, 'success');
    } catch (err) {
      toast((err && err.message) || '导出失败', 'error');
    } finally {
      setBtnLoading(button, false);
    }
  }

  function onProxyTableClick(event) {
    var button = event.target.closest ? event.target.closest('button[data-action]') : null;
    if (!button) return;
    var proxy = button.getAttribute('data-proxy') || '';
    if (!proxy) return;
    var action = button.getAttribute('data-action');
    if (action === 'test') testProxy(proxy, button);
    else if (action === 'delete') deleteProxy(proxy);
  }

  function onProxyPagerClick(event) {
    var button = event.target.closest ? event.target.closest('button[data-page]') : null;
    if (!button || button.disabled) return;
    var page = toNum(button.getAttribute('data-page'));
    if (!isFinite(page) || page < 1) return;
    state.proxies.page = page;
    loadProxies();
  }

  /* ==================== 代理服务器页 ==================== */

  var PS_STRATEGY_LABELS = {
    least_latency: '最低延迟优先',
    round_robin: '轮询',
    random: '随机'
  };
  var PS_DEFAULT_CONFIG_KEYS = [
    'PROXY_SERVER_ENABLED', 'PROXY_SERVER_HTTP_PORT', 'PROXY_SERVER_SOCKS5_PORT',
    'PROXY_SERVER_STRATEGY', 'PROXY_SERVER_REFRESH_SECONDS',
    'PROXY_SERVER_MAX_CANDIDATES', 'PROXY_SERVER_TEST_URLS', 'PROXY_SERVER_SEARCH_TEST_URLS',
    'PROXY_SERVER_COUNTRIES'
  ];
  var PS_CONFIG_FIELD_MAP = {
    PROXY_SERVER_ENABLED: 'ps-enabled',
    PROXY_SERVER_HTTP_PORT: 'ps-http-port',
    PROXY_SERVER_SOCKS5_PORT: 'ps-socks5-port',
    PROXY_SERVER_STRATEGY: 'ps-strategy',
    PROXY_SERVER_REFRESH_SECONDS: 'ps-refresh-seconds',
    PROXY_SERVER_MAX_CANDIDATES: 'ps-max-candidates',
    PROXY_SERVER_TEST_URLS: 'ps-test-urls',
    PROXY_SERVER_SEARCH_TEST_URLS: 'ps-search-test-urls'
  };

  function enterProxyServer() {
    loadProxyServerStatus({ fillForm: true });
    addPoller(state.proxyServer.pollKey, function () {
      return loadProxyServerStatus({ quiet: true });
    }, 5000);
  }

  function leaveProxyServer() {
    removePollersByPrefix('proxyServer:');
    togglePsCountryPanel(false);
  }

  async function loadProxyServerStatus(options) {
    options = options || {};
    try {
      var result = await api('/proxy-server', { silent: true });
      var data = result.data || {};
      state.proxyServer.data = data;
      renderProxyServerStatus(data);
      renderPsCountryFilter(data);
      renderProxyServerCandidates(data);
      if (options.fillForm || !state.proxyServer.formLoaded) {
        fillProxyServerForm(data);
        state.proxyServer.formLoaded = true;
      }
    } catch (err) {
      if (err && err.status === 401) return;
      if (!state.proxyServer.data) {
        var box = el('proxy-server-status');
        if (box) box.innerHTML = placeholderHtml('代理服务器状态加载失败：' + (err.message || '未知错误'), true);
        var meta = el('proxy-server-meta');
        if (meta) meta.textContent = '状态加载失败';
      }
      if (!options.quiet) toast('代理服务器状态加载失败：' + (err.message || '未知错误'), 'error');
    }
  }

  function psBool(value) {
    return value === true || value === 1 || value === '1' || String(value).toLowerCase() === 'true';
  }

  function psConfigUrlArray(value) {
    if (typeof value === 'string') {
      try { value = JSON.parse(value); } catch (err) { value = []; }
    }
    return Array.isArray(value) ? value.map(String) : [];
  }

  function psSearchTestUrls(data) {
    var status = (data && data.status) || {};
    if (Array.isArray(status.search_urls) && status.search_urls.length) return status.search_urls.map(String);
    var config = (data && data.config) || {};
    return psConfigUrlArray(config.PROXY_SERVER_SEARCH_TEST_URLS);
  }

  function psCodeArray(value) {
    if (typeof value === 'string') {
      try { value = JSON.parse(value); } catch (err) { value = []; }
    }
    return Array.isArray(value) ? value.map(String).filter(Boolean) : [];
  }

  function psCountryOptions(data) {
    var status = (data && data.status) || {};
    var list = Array.isArray(status.countries) ? status.countries : [];
    var seen = {};
    var options = [];
    list.forEach(function (item) {
      if (!item) return;
      var code = String(item.code || '').trim().toUpperCase();
      if (!code || seen[code]) return;
      seen[code] = true;
      options.push({ code: code, name: String(item.name || code), count: toNum(item.count) || 0 });
    });
    return options;
  }

  function psEffectiveCountries(data) {
    var status = (data && data.status) || {};
    var source = Array.isArray(status.selected_countries) ? status.selected_countries :
      ((data && data.config) || {}).PROXY_SERVER_COUNTRIES;
    return psCodeArray(source).map(function (code) { return String(code || '').trim().toUpperCase(); }).filter(Boolean);
  }

  function psCountryLabel(code, options) {
    code = String(code || '').toUpperCase();
    for (var i = 0; i < options.length; i += 1) {
      if (options[i].code === code) return options[i].name;
    }
    return code || '未知';
  }

  function psUpdateCountrySummary(options) {
    var button = el('btn-ps-country');
    if (!button) return;
    var selection = state.proxyServer.countrySelection;
    if (!selection.length) {
      button.textContent = '全部国家';
      return;
    }
    var names = selection.map(function (code) { return psCountryLabel(code, options); });
    var text = names.length > 3 ? names.slice(0, 3).join('、') + ' 等' : names.join('、');
    button.textContent = '国家：' + text + '（' + selection.length + '）';
  }

  function renderPsCountryFilter(data) {
    var options = psCountryOptions(data);
    if (!state.proxyServer.countryDirty) {
      state.proxyServer.countrySelection = psEffectiveCountries(data);
    } else {
      state.proxyServer.countrySelection = state.proxyServer.countrySelection.map(function (code) {
        return String(code || '').trim().toUpperCase();
      }).filter(Boolean);
    }
    var selection = state.proxyServer.countrySelection;
    var optionsBox = el('ps-country-options');
    if (optionsBox) {
      if (!options.length) {
        optionsBox.innerHTML = '<div class="ps-country-empty">暂无可用国家（等待调度器测速）</div>';
      } else {
        optionsBox.innerHTML = options.map(function (item) {
          var checked = selection.indexOf(item.code) >= 0;
          return '<label class="ps-country-option"><input type="checkbox" data-country-code="' + esc(item.code) + '"' +
            (checked ? ' checked' : '') + '>' +
            '<span>' + esc(item.name) + '</span>' +
            '<span class="tag tag-accent">' + esc(item.code) + '</span>' +
            '<span class="ps-country-count">' + fmtNum(item.count) + ' 个</span></label>';
        }).join('');
      }
    }
    psUpdateCountrySummary(options);
    var panel = el('ps-country-panel');
    if (panel) panel.classList.toggle('hidden', !state.proxyServer.countryPanelOpen);
    var button = el('btn-ps-country');
    if (button) button.setAttribute('aria-expanded', state.proxyServer.countryPanelOpen ? 'true' : 'false');
  }

  function togglePsCountryPanel(force) {
    state.proxyServer.countryPanelOpen = typeof force === 'boolean' ? force : !state.proxyServer.countryPanelOpen;
    var panel = el('ps-country-panel');
    if (panel) panel.classList.toggle('hidden', !state.proxyServer.countryPanelOpen);
    var button = el('btn-ps-country');
    if (button) button.setAttribute('aria-expanded', state.proxyServer.countryPanelOpen ? 'true' : 'false');
  }

  function collectPsCountrySelection() {
    var box = el('ps-country-options');
    if (!box) return [];
    return $all('input[data-country-code]', box).filter(function (input) {
      return input.checked;
    }).map(function (input) {
      return String(input.getAttribute('data-country-code') || '').toUpperCase();
    }).filter(Boolean);
  }

  function onPsCountryOptionChange() {
    state.proxyServer.countrySelection = collectPsCountrySelection();
    state.proxyServer.countryDirty = true;
    psUpdateCountrySummary(psCountryOptions(state.proxyServer.data || {}));
  }

  function psSelectAllCountries() {
    var options = psCountryOptions(state.proxyServer.data || {});
    state.proxyServer.countrySelection = options.map(function (item) { return item.code; });
    state.proxyServer.countryDirty = true;
    renderPsCountryFilter(state.proxyServer.data || {});
  }

  function psClearCountries() {
    state.proxyServer.countrySelection = [];
    state.proxyServer.countryDirty = true;
    renderPsCountryFilter(state.proxyServer.data || {});
  }

  async function applyPsCountryFilter(button) {
    state.proxyServer.countrySelection = collectPsCountrySelection();
    setBtnLoading(button, true);
    try {
      var result = await api('/proxy-server', {
        method: 'PUT',
        body: { countries: state.proxyServer.countrySelection.slice() },
        silent: true
      });
      toast(result.message || '国家筛选已保存，调度器将在 1~2 秒内生效', 'success');
      state.proxyServer.countryDirty = false;
      if (state.proxyServer.data && state.proxyServer.data.status) {
        state.proxyServer.data.status.selected_countries = state.proxyServer.countrySelection.slice();
      }
      togglePsCountryPanel(false);
      renderPsCountryFilter(state.proxyServer.data || {});
      setTimeout(function () {
        if (state.route === 'proxy-server') loadProxyServerStatus({ quiet: true });
      }, 1300);
    } catch (err) {
      if (err && err.status !== 401) toast((err && err.message) || '国家筛选保存失败', 'error');
    } finally {
      setBtnLoading(button, false);
    }
  }

  function psCountryCell(item) {
    item = item || {};
    var name = item.country_name ? String(item.country_name).trim() : '';
    var code = item.country_code ? String(item.country_code).trim() : '';
    if (!name && !code) return '<td>--</td>';
    var html = name ? esc(name) : '';
    if (code) html += (html ? ' ' : '') + '<span class="tag tag-accent">' + esc(code) + '</span>';
    return '<td>' + html + '</td>';
  }

  function psStrategyLabel(strategy) {
    var key = String(strategy || '');
    return PS_STRATEGY_LABELS[key] || dash(strategy);
  }

  function psStatusView(status) {
    status = status || {};
    var listeners = status.listeners || {};
    var http = listeners.http || {};
    var socks5 = listeners.socks5 || {};
    var enabled = status.enabled !== false;
    var running = !!status.running;
    var anyRunning = !!http.running || !!socks5.running;
    if (!enabled) return { text: '已停止', badgeClass: 'badge-muted' };
    if (running && http.running && socks5.running) return { text: '运行中', badgeClass: 'badge-ok' };
    if (anyRunning) return { text: '部分失败', badgeClass: 'badge-warn' };
    return { text: '未运行', badgeClass: 'badge-danger' };
  }

  function psStatusItem(label, valueHtml, metaHtml) {
    return '<div class="ps-status-item">' +
      '<div class="ps-status-label">' + esc(label) + '</div>' +
      '<div class="ps-status-value">' + valueHtml + '</div>' +
      (metaHtml ? '<div class="ps-status-meta">' + metaHtml + '</div>' : '') +
      '</div>';
  }

  function psListenerItem(label, listener) {
    listener = listener || {};
    var running = !!listener.running;
    var port = isNum(listener.port) ? toNum(listener.port) : 0;
    var error = listener.error ? String(listener.error) : '';
    return '<div class="ps-status-item">' +
      '<div class="ps-status-label">' + esc(label) + '</div>' +
      '<div class="ps-status-value"><span class="mono">:' + esc(port || '--') + '</span>' +
      '<span class="pill ' + (running ? 'ok' : 'bad') + '">' + (running ? '监听正常' : '监听异常') + '</span></div>' +
      '<div class="ps-status-meta">' + (running ? '端口监听中' : '未监听') + '</div>' +
      (error ? '<div class="ps-status-error" title="' + esc(error) + '">' + esc(error) + '</div>' : '') +
      '</div>';
  }

  function renderProxyServerStatus(data) {
    data = data || {};
    var status = data.status || {};
    var config = data.config || {};
    var portRanges = data.port_ranges || {};
    var meta = el('proxy-server-meta');
    var notice = el('proxy-server-offline');
    var box = el('proxy-server-status');
    var empty = !status || !Object.keys(status).length;
    if (notice) notice.classList.toggle('hidden', !empty);
    if (meta) {
      meta.textContent = '延迟测速 + 负载均衡 · 更新于 ' + fmtTime(data.updated_at) + ' · ' +
        (empty ? '调度器未运行，网关状态不可用' : '状态同步自调度器（每 5 秒刷新）');
    }
    if (!box) return;
    var httpPort = isNum(config.PROXY_SERVER_HTTP_PORT) ? toNum(config.PROXY_SERVER_HTTP_PORT) : '--';
    var socksPort = isNum(config.PROXY_SERVER_SOCKS5_PORT) ? toNum(config.PROXY_SERVER_SOCKS5_PORT) : '--';
    if (empty) {
      box.innerHTML = psStatusItem('网关状态',
        '<span class="badge badge-muted">调度器未运行</span>',
        '网关由调度器进程托管；当前配置：' + (psBool(config.PROXY_SERVER_ENABLED) ? '已启用' : '未启用')) +
        psStatusItem('HTTP 代理端口', '<span class="mono">:' + esc(httpPort) + '</span>',
          '范围 ' + esc((portRanges.http || [8890, 8899]).join('-'))) +
        psStatusItem('SOCKS5 代理端口', '<span class="mono">:' + esc(socksPort) + '</span>',
          '范围 ' + esc((portRanges.socks5 || [10890, 10899]).join('-'))) +
        psStatusItem('负载均衡策略', esc(psStrategyLabel(config.PROXY_SERVER_STRATEGY)),
          '保存配置后可随调度器启动生效') +
        psStatusItem('可用性测试目标',
          fmtNum(psConfigUrlArray(config.PROXY_SERVER_SEARCH_TEST_URLS).length) + ' <span class="faint">个地址</span>',
          '负载均衡准入：需全部通过');
      return;
    }
    var view = psStatusView(status);
    var listeners = status.listeners || {};
    var stats = status.stats || {};
    var counts = status.candidates_count || {};
    var testUrls = Array.isArray(status.test_urls) ? status.test_urls : [];
    var searchUrls = psSearchTestUrls({ status: status, config: config });
    var searchRequired = status.search_required === true;
    var html = '';
    html += psStatusItem('网关状态',
      '<span class="badge ' + view.badgeClass + '">' + esc(view.text) + '</span>',
      '启用：' + (status.enabled ? '是' : '否') + ' · 策略：' + esc(psStrategyLabel(status.strategy)) +
      ' · 测速间隔 ' + fmtNum(status.refresh_seconds) + ' 秒');
    html += psListenerItem('HTTP 监听', listeners.http);
    html += psListenerItem('SOCKS5 监听', listeners.socks5);
    html += psStatusItem('候选代理',
      fmtNum(counts.http) + ' <span class="faint">HTTP</span> / ' + fmtNum(counts.socks5) + ' <span class="faint">SOCKS5</span>',
      '按策略参与负载均衡 · 每协议上限 ' +
      fmtNum(isNum(config.PROXY_SERVER_MAX_CANDIDATES) ? toNum(config.PROXY_SERVER_MAX_CANDIDATES) : 0));
    html += psStatusItem('连接统计',
      fmtNum(stats.active) + ' <span class="faint">活跃</span>',
      '累计 ' + fmtNum(stats.connections) + ' · 上游错误 ' + fmtNum(stats.upstream_errors));
    html += psStatusItem('流量统计',
      fmtBytes(stats.bytes_in) + ' <span class="faint">↓</span> / ' + fmtBytes(stats.bytes_out) + ' <span class="faint">↑</span>',
      '下行 / 上行字节');
    html += psStatusItem('测速目标',
      fmtNum(testUrls.length) + ' <span class="faint">个地址</span>',
      testUrls.length ? testUrls.map(esc).join(' / ') : '--');
    html += psStatusItem('可用性测试目标',
      fmtNum(searchUrls.length) + ' <span class="faint">个地址</span>' +
      (searchRequired ? ' <span class="badge badge-warn">负载均衡准入：需全部通过</span>' : ''),
      (searchUrls.length ? searchUrls.map(esc).join(' / ') : '--') +
      (searchRequired ? ' · 未通过全部测试的代理不会进入负载均衡（仅作用于代理服务器候选，不影响默认代理池）' : ' · 未启用搜索引擎准入测试'));
    html += psStatusItem('最近测速',
      esc(fmtTime(status.checked_at)),
      stats.started_at ? '网关启动于 ' + esc(fmtTime(stats.started_at)) : '');
    if (stats.last_error) {
      html += '<div class="ps-status-item">' +
        '<div class="ps-status-label">最近错误</div>' +
        '<div class="ps-status-error">' + esc(String(stats.last_error)) + '</div></div>';
    }
    box.innerHTML = html;
  }

  function fillProxyServerForm(data) {
    data = data || {};
    var config = data.config || {};
    var enabled = el('ps-enabled');
    if (enabled) enabled.checked = psBool(config.PROXY_SERVER_ENABLED);
    var httpPort = el('ps-http-port');
    if (httpPort) httpPort.value = isNum(config.PROXY_SERVER_HTTP_PORT) ? String(toNum(config.PROXY_SERVER_HTTP_PORT)) : '';
    var socksPort = el('ps-socks5-port');
    if (socksPort) socksPort.value = isNum(config.PROXY_SERVER_SOCKS5_PORT) ? String(toNum(config.PROXY_SERVER_SOCKS5_PORT)) : '';
    var strategy = el('ps-strategy');
    if (strategy) {
      var strategyValue = String(config.PROXY_SERVER_STRATEGY || 'least_latency');
      strategy.value = PS_STRATEGY_LABELS[strategyValue] ? strategyValue : 'least_latency';
    }
    var refresh = el('ps-refresh-seconds');
    if (refresh) refresh.value = isNum(config.PROXY_SERVER_REFRESH_SECONDS) ? String(toNum(config.PROXY_SERVER_REFRESH_SECONDS)) : '';
    var maxCandidates = el('ps-max-candidates');
    if (maxCandidates) maxCandidates.value = isNum(config.PROXY_SERVER_MAX_CANDIDATES) ? String(toNum(config.PROXY_SERVER_MAX_CANDIDATES)) : '';
    var testUrls = el('ps-test-urls');
    if (testUrls) {
      var urls = psConfigUrlArray(config.PROXY_SERVER_TEST_URLS);
      try { testUrls.value = JSON.stringify(urls, null, 2); } catch (err) { testUrls.value = '[]'; }
    }
    var searchTestUrls = el('ps-search-test-urls');
    if (searchTestUrls) {
      var searchUrls = psConfigUrlArray(config.PROXY_SERVER_SEARCH_TEST_URLS);
      try { searchTestUrls.value = JSON.stringify(searchUrls, null, 2); } catch (err) { searchTestUrls.value = '[]'; }
    }
    psClearFormErrors();
  }

  function psClearFormErrors() {
    $all('#proxy-server-form .field').forEach(function (field) {
      field.classList.remove('has-error');
      var error = field.querySelector('.field-error');
      if (error) error.textContent = '';
    });
  }

  function psMarkFormError(id, message) {
    var node = el(id);
    if (!node) return;
    var field = node.closest ? node.closest('.field') : null;
    if (!field) return;
    field.classList.add('has-error');
    var error = field.querySelector('.field-error');
    if (error) error.textContent = message;
  }

  function psReadInt(id, label, min, max, errors) {
    var node = el(id);
    var raw = node ? String(node.value == null ? '' : node.value).trim() : '';
    if (!raw) {
      errors[id] = '请输入' + label;
      return null;
    }
    var number = Number(raw);
    if (!isFinite(number) || Math.floor(number) !== number) {
      errors[id] = label + '必须为整数';
      return null;
    }
    if (number < min || number > max) {
      errors[id] = label + '需在 ' + min + ' ~ ' + max + ' 之间';
      return null;
    }
    return number;
  }

  function psCollectUrlField(id, label, errors) {
    var node = el(id);
    var raw = node ? String(node.value == null ? '' : node.value).trim() : '';
    if (!raw) {
      errors[id] = '请填写' + label + '（JSON 数组，1~6 个 http(s) 地址）';
      return [];
    }
    try {
      var parsed = JSON.parse(raw);
      if (!Array.isArray(parsed)) {
        errors[id] = label + '必须是 JSON 数组';
      } else if (!parsed.length || parsed.length > 6) {
        errors[id] = label + '需为 1~6 个地址';
      } else {
        var invalid = parsed.filter(function (item) {
          return typeof item !== 'string' || !/^https?:\/\/\S+$/i.test(item.trim());
        });
        if (invalid.length) errors[id] = label + '中的每个地址都必须以 http:// 或 https:// 开头';
        else return parsed.map(function (item) { return item.trim(); });
      }
    } catch (err) {
      errors[id] = label + ' JSON 解析失败：' + err.message;
    }
    return [];
  }

  function collectProxyServerConfig() {
    var errors = {};
    var httpPort = psReadInt('ps-http-port', 'HTTP 端口', 8890, 8899, errors);
    var socksPort = psReadInt('ps-socks5-port', 'SOCKS5 端口', 10890, 10899, errors);
    var refreshSeconds = psReadInt('ps-refresh-seconds', '测速间隔', 10, 600, errors);
    var maxCandidates = psReadInt('ps-max-candidates', '候选上限', 5, 500, errors);
    var strategyNode = el('ps-strategy');
    var strategy = strategyNode ? String(strategyNode.value || '') : '';
    if (!PS_STRATEGY_LABELS[strategy]) {
      errors['ps-strategy'] = '请选择有效的负载均衡策略';
      strategy = 'least_latency';
    }
    var urls = psCollectUrlField('ps-test-urls', '上游测速目标', errors);
    var searchTestUrls = psCollectUrlField('ps-search-test-urls', '搜索引擎可用性准入测试地址', errors);
    var enabledNode = el('ps-enabled');
    return {
      errors: errors,
      payload: {
        enabled: !!(enabledNode && enabledNode.checked),
        http_port: httpPort,
        socks5_port: socksPort,
        strategy: strategy,
        refresh_seconds: refreshSeconds,
        max_candidates: maxCandidates,
        test_urls: urls,
        search_test_urls: searchTestUrls
      }
    };
  }

  function onProxyServerFormInput(event) {
    var target = event.target;
    if (!target || !target.closest) return;
    var field = target.closest('.field');
    if (!field) return;
    field.classList.remove('has-error');
    var error = field.querySelector('.field-error');
    if (error) error.textContent = '';
  }

  async function saveProxyServerConfig(button) {
    psClearFormErrors();
    var collected = collectProxyServerConfig();
    var errorIds = Object.keys(collected.errors);
    if (errorIds.length) {
      errorIds.forEach(function (id) { psMarkFormError(id, collected.errors[id]); });
      toast('请检查代理服务器配置', 'warning');
      var first = errorIds.length ? el(errorIds[0]) : null;
      var field = first && first.closest ? first.closest('.field') : null;
      if (field && field.scrollIntoView) field.scrollIntoView({ block: 'nearest' });
      return;
    }
    setBtnLoading(button, true);
    try {
      var result = await api('/proxy-server', { method: 'PUT', body: collected.payload, silent: true });
      toast(result.message || '代理服务器配置已保存，调度器将在 1~2 秒内生效', 'success');
      await loadProxyServerStatus({ fillForm: true });
      setTimeout(function () {
        if (state.route === 'proxy-server') loadProxyServerStatus({ quiet: true });
      }, 1600);
    } catch (err) {
      if (err && err.status === 401) return;
      if (err && err.payload && err.payload.details && typeof err.payload.details === 'object') {
        Object.keys(err.payload.details).forEach(function (key) {
          var id = PS_CONFIG_FIELD_MAP[key] || key;
          psMarkFormError(id, String(err.payload.details[key]));
        });
      }
      toast((err && err.message) || '代理服务器配置保存失败', 'error');
    } finally {
      setBtnLoading(button, false);
    }
  }

  async function refreshProxyServerNow(button) {
    setBtnLoading(button, true);
    try {
      var result = await api('/proxy-server/refresh', { method: 'POST', silent: true });
      toast(result.message || '已触发上游代理测速刷新', 'success');
      setTimeout(function () {
        if (state.route === 'proxy-server') loadProxyServerStatus({ quiet: true });
      }, 1500);
    } catch (err) {
      if (err && err.status !== 401) toast((err && err.message) || '触发测速刷新失败', 'error');
    } finally {
      setBtnLoading(button, false);
    }
  }

  async function resetProxyServerConfig(button) {
    var data = state.proxyServer.data || {};
    var keys = Object.keys(data.config || {}).filter(function (key) {
      return key.indexOf('PROXY_SERVER_') === 0;
    });
    if (!keys.length) keys = PS_DEFAULT_CONFIG_KEYS.slice();
    var confirmed = await confirmDialog({
      title: '恢复代理服务器默认配置',
      message: '确定将代理服务器相关配置（' + keys.join('、') + '）恢复为默认值吗？调度器将在 1~2 秒内按默认配置生效。',
      confirmText: '恢复默认',
      danger: true
    });
    if (!confirmed) return;
    setBtnLoading(button, true);
    try {
      var result = await api('/config/reset', { method: 'POST', body: { keys: keys }, silent: true });
      toast(result.message || '已恢复默认值', 'success');
      state.proxyServer.countryDirty = false;
      await loadProxyServerStatus({ fillForm: true });
    } catch (err) {
      if (err && err.status !== 401) toast((err && err.message) || '恢复默认失败', 'error');
    } finally {
      setBtnLoading(button, false);
    }
  }

  function searchTargetLabel(url) {
    var text = String(url || '').toLowerCase();
    if (text.indexOf('baidu.') >= 0) return '百度';
    if (text.indexOf('google.') >= 0) return 'Google';
    if (text.indexOf('bing.') >= 0) return 'Bing';
    if (text.indexOf('sogou.') >= 0) return '搜狗';
    if (text.indexOf('so.com') >= 0 || text.indexOf('360.') >= 0) return '360';
    var match = text.match(/^https?:\/\/([^/:?#]+)/);
    return match ? match[1] : String(url || '--');
  }

  function psSearchCell(value, url) {
    var title = ' title="' + esc(url) + '"';
    if (value === true) return '<span class="ps-check ok"' + title + '>✓</span>';
    if (value === false) return '<span class="ps-check bad"' + title + '>✗</span>';
    return '<span class="ps-check idle"' + title + '>--</span>';
  }

  function renderProxyServerCandidates(data) {
    data = data || {};
    var status = data.status || {};
    var searchUrls = psSearchTestUrls(data);
    var head = el('proxy-server-candidate-head');
    var tbody = el('proxy-server-candidate-tbody');
    var meta = el('proxy-server-candidates-meta');
    if (head) {
      head.innerHTML = '<th>代理</th><th>协议</th><th>国家</th><th>地区</th><th>延迟(ms)</th>' +
        searchUrls.map(function (url) {
          return '<th title="' + esc(url) + '">' + esc(searchTargetLabel(url)) + '</th>';
        }).join('') +
        '<th>连续失败</th><th>冷却</th><th>最近测速</th>';
    }
    var list = Array.isArray(status.candidates) ? status.candidates.slice() : [];
    list.sort(function (a, b) {
      var left = toNum(a && a.latency_ms);
      var right = toNum(b && b.latency_ms);
      var leftValid = isFinite(left);
      var rightValid = isFinite(right);
      if (!leftValid && !rightValid) return 0;
      if (!leftValid) return 1;
      if (!rightValid) return -1;
      return left - right;
    });
    var selectedCountries = psEffectiveCountries(data);
    if (meta) {
      var counts = status.candidates_count || {};
      meta.textContent = (searchUrls.length ? '均通过搜索引擎可用性测试 · ' : '') +
        '共 ' + fmtNum(list.length) + ' 个候选 · HTTP ' + fmtNum(counts.http) +
        ' / SOCKS5 ' + fmtNum(counts.socks5) + ' · 按延迟升序';
    }
    var filterMeta = el('ps-country-filter-meta');
    if (filterMeta) {
      filterMeta.textContent = selectedCountries.length
        ? '已选 ' + fmtNum(selectedCountries.length) + ' 个国家（后端仅保留所选国家的候选）'
        : '未选择国家（全部国家的候选）';
    }
    if (!tbody) return;
    if (!list.length) {
      tbody.innerHTML = emptyRow(8 + searchUrls.length,
        selectedCountries.length
          ? '当前所选国家下没有通过可用性测试的候选'
          : '暂无通过百度/Google 可用性测试的候选（未通过的代理不会进入负载均衡）');
      return;
    }
    var nowSec = Date.now() / 1000;
    tbody.innerHTML = list.map(function (item) {
      item = item || {};
      var latency = isNum(item.latency_ms) ? fmtNum(item.latency_ms) + ' ms' : '--';
      var cooldown = '—';
      var cooldownValue = toNum(item.cooldown);
      if (isFinite(cooldownValue) && cooldownValue > nowSec) {
        cooldown = '剩余 ' + fmtNum(Math.ceil(cooldownValue - nowSec)) + ' s';
      }
      var searchOk = item.search_ok && typeof item.search_ok === 'object' ? item.search_ok : {};
      var searchCells = searchUrls.map(function (url) {
        return '<td>' + psSearchCell(searchOk[url], url) + '</td>';
      }).join('');
      return '<tr>' +
        '<td><span class="mono">' + esc(dash(item.proxy)) + '</span></td>' +
        '<td><span class="tag">' + esc(dash(item.protocol)) + '</span></td>' +
        psCountryCell(item) +
        '<td>' + esc(dash(item.region)) + '</td>' +
        '<td class="nowrap">' + latency + '</td>' +
        searchCells +
        '<td class="nowrap">' + fmtNum(item.failures || 0) + '</td>' +
        '<td class="nowrap">' + esc(cooldown) + '</td>' +
        '<td class="nowrap">' + esc(fmtTime(item.checked_at)) + '</td>' +
        '</tr>';
    }).join('');
  }


  /* ==================== 运行日志页 ==================== */

  function enterLogs() {
    loadLogs();
    syncLogAutoPoller();
  }

  function leaveLogs() {
    removePoller('logs:auto');
  }

  function syncLogAutoPoller() {
    var auto = el('log-auto');
    if (auto && auto.checked) addPoller('logs:auto', loadLogs, 5000);
    else removePoller('logs:auto');
  }

  async function loadLogs() {
    var p = state.logs;
    try {
      var result = await api('/logs', {
        query: { type: p.type, lines: p.lines, keyword: p.keyword },
        silent: true
      });
      var data = result.data || {};
      p.files = Array.isArray(data.files) ? data.files : [];
      p.selected = data.selected || '';
      renderLogFiles();
      renderLogContent(data);
    } catch (err) {
      if (err && err.status === 401) return;
      var pre = el('log-content');
      if (pre) {
        pre.textContent = '日志加载失败：' + ((err && err.message) || '未知错误');
        pre.classList.remove('is-empty');
      }
      if (!p.files.length) toast('日志加载失败：' + ((err && err.message) || '未知错误'), 'error');
    }
  }

  function renderLogFiles() {
    var box = el('log-files');
    if (!box) return;
    var files = state.logs.files;
    if (!files.length) {
      box.innerHTML = placeholderHtml('暂无日志文件');
      return;
    }
    box.innerHTML = files.map(function (file) {
      file = file || {};
      var name = String(file.name || '');
      var type = name.replace(/\.log$/i, '');
      var active = name === state.logs.selected;
      return '<button type="button" class="log-file' + (active ? ' active' : '') + '" data-log-type="' + esc(type) + '">' +
        '<span class="log-file-name">' + esc(name) + '</span>' +
        '<span class="log-file-meta">' + esc(fmtBytes(file.size)) + ' · ' + esc(fmtTime(file.modified)) + '</span>' +
        '</button>';
    }).join('');
  }

  function renderLogContent(data) {
    var pre = el('log-content');
    var meta = el('log-meta');
    if (!pre) return;
    var content = Array.isArray(data.content) ? data.content : [];
    var keyword = state.logs.keyword;
    var atBottom = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 24;
    pre.textContent = content.length ? content.join('\n') : (keyword ? '没有匹配关键字的日志行' : '暂无日志内容');
    pre.classList.toggle('is-empty', !content.length);
    var scrollToggle = el('log-scroll');
    if (content.length && ((scrollToggle && scrollToggle.checked) || atBottom)) {
      pre.scrollTop = pre.scrollHeight;
    }
    if (meta) {
      var fileName = state.logs.selected || data.selected || '--';
      var selectedFile = null;
      state.logs.files.forEach(function (file) {
        if (file && file.name === state.logs.selected) selectedFile = file;
      });
      var pieces = [fileName, content.length + ' 行'];
      if (selectedFile) pieces.push(fmtBytes(selectedFile.size));
      if (data.truncated) pieces.push('已截断');
      if (keyword) pieces.push('关键字：' + keyword);
      meta.textContent = pieces.join(' · ');
    }
  }

  function onLogFilesClick(event) {
    var button = event.target.closest ? event.target.closest('[data-log-type]') : null;
    if (!button) return;
    var type = button.getAttribute('data-log-type');
    if (!type) return;
    if (LOG_TYPES.indexOf(type) < 0) {
      toast('该日志类型暂不支持在线查看', 'warning');
      return;
    }
    var select = el('log-type');
    if (select) select.value = type;
    state.logs.type = type;
    loadLogs();
  }

  /* ==================== 事件绑定与启动 ==================== */

  function bindClick(id, handler) {
    var node = el(id);
    if (!node) return;
    node.addEventListener('click', function (event) {
      event.preventDefault();
      handler(event);
    });
  }

  function bindEvents() {
    var loginForm = el('login-form');
    if (loginForm) {
      loginForm.addEventListener('submit', function (event) {
        event.preventDefault();
        doLogin();
      });
    }
    ['login-username', 'login-password'].forEach(function (id) {
      var node = el(id);
      if (node) node.addEventListener('input', function () { showLoginError(''); });
    });

    var menuToggle = el('menu-toggle');
    if (menuToggle) {
      menuToggle.addEventListener('click', function () {
        var sidebar = el('sidebar');
        if (sidebar && sidebar.classList.contains('open')) closeSidebar();
        else openSidebar();
      });
    }
    var sidebarBackdrop = el('sidebar-backdrop');
    if (sidebarBackdrop) sidebarBackdrop.addEventListener('click', closeSidebar);
    var sidebarNav = el('sidebar-nav');
    if (sidebarNav) {
      sidebarNav.addEventListener('click', function (event) {
        /* 站内路由与外链（API 门户）点击后都收起移动端侧边栏 */
        var link = event.target.closest ? event.target.closest('a') : null;
        if (link) closeSidebar();
      });
    }

    bindClick('btn-fetch', function () { runAction('fetch', el('btn-fetch')); });
    bindClick('btn-check', function () { runAction('check', el('btn-check')); });
    bindClick('btn-source-check', function () { runSourceCheckAction(el('btn-source-check')); });
    bindClick('btn-region-backfill', function () { runAction('region-backfill', el('btn-region-backfill')); });
    bindClick('btn-anonymity-backfill', function () { runAction('anonymity-backfill', el('btn-anonymity-backfill')); });
    bindClick('btn-top-refresh', refreshCurrentPage);
    bindClick('btn-logout', logout);

    bindClick('modal-close', closeModal);
    bindClick('modal-backdrop', closeModal);
    bindClick('drawer-close', closeDrawer);
    bindClick('drawer-backdrop', closeDrawer);
    document.addEventListener('keydown', function (event) {
      if (event.key !== 'Escape') return;
      if (modalState.open) { closeModal(); return; }
      var drawer = el('drawer-root');
      if (drawer && !drawer.classList.contains('hidden')) closeDrawer();
      else closeSidebar();
    });

    window.addEventListener('hashchange', handleRoute);

    var rangeBox = el('dash-range');
    if (rangeBox) {
      rangeBox.addEventListener('click', function (event) {
        var button = event.target.closest ? event.target.closest('button[data-range]') : null;
        if (button) applyChartRange(button.getAttribute('data-range'));
      });
    }

    var sourceSearch = el('source-search');
    if (sourceSearch) sourceSearch.addEventListener('input', debounce(renderSourceTable, 220));
    var sourceStatusFilter = el('source-status-filter');
    if (sourceStatusFilter) sourceStatusFilter.addEventListener('change', renderSourceTable);
    bindClick('btn-sources-refresh', function () { loadSources(); });
    bindClick('btn-source-check-all', function () { startSourceCheck(el('btn-source-check-all')); });
    bindClick('btn-source-add', function () { openSourceForm(null); });
    var sourceBody = el('source-tbody');
    if (sourceBody) {
      sourceBody.addEventListener('click', onSourceTableClick);
      sourceBody.addEventListener('change', onSourceTableChange);
    }

    bindClick('btn-config-refresh', function () {
      state.config = null;
      loadConfig();
    });
    bindClick('btn-config-reset-all', function () { resetConfig([], el('btn-config-reset-all')); });
    bindClick('btn-config-save', function () { saveConfig(el('btn-config-save')); });
    var configGroups = el('config-groups');
    if (configGroups) {
      configGroups.addEventListener('click', onConfigGroupsClick);
      configGroups.addEventListener('input', onConfigGroupsInput);
      configGroups.addEventListener('change', onConfigGroupsInput);
    }

    bindClick('btn-proxy-filter', applyProxyFilters);
    bindClick('btn-proxy-reset', resetProxyFilters);
    bindClick('btn-proxy-clear', clearProxyPool);
    bindClick('btn-export-csv', function () { exportProxies('csv', el('btn-export-csv')); });
    bindClick('btn-export-txt', function () { exportProxies('txt', el('btn-export-txt')); });
    ['proxy-type-filter', 'proxy-anon-filter'].forEach(function (id) {
      var node = el(id);
      if (node) node.addEventListener('change', applyProxyFilters);
    });
    ['proxy-q', 'proxy-region'].forEach(function (id) {
      var node = el(id);
      if (!node) return;
      node.addEventListener('keydown', function (event) {
        if (event.key !== 'Enter') return;
        event.preventDefault();
        applyProxyFilters();
      });
    });
    var pageSize = el('proxy-page-size');
    if (pageSize) {
      pageSize.addEventListener('change', function () {
        var size = toNum(pageSize.value);
        state.proxies.page_size = isFinite(size) ? size : 20;
        state.proxies.page = 1;
        loadProxies();
      });
    }
    var proxyTable = el('proxy-table');
    if (proxyTable) proxyTable.addEventListener('click', onProxySort);
    var proxyBody = el('proxy-tbody');
    if (proxyBody) proxyBody.addEventListener('click', onProxyTableClick);
    var proxyPager = el('proxy-pager');
    if (proxyPager) proxyPager.addEventListener('click', onProxyPagerClick);

    bindClick('btn-ps-refresh', function () {
      var button = el('btn-ps-refresh');
      state.proxyServer.formLoaded = false;
      setBtnLoading(button, true);
      var done = function () { setBtnLoading(button, false); };
      Promise.resolve(loadProxyServerStatus({ fillForm: true })).then(done, done);
    });
    bindClick('btn-ps-save', function () { saveProxyServerConfig(el('btn-ps-save')); });
    bindClick('btn-ps-test-now', function () { refreshProxyServerNow(el('btn-ps-test-now')); });
    bindClick('btn-ps-reset', function () { resetProxyServerConfig(el('btn-ps-reset')); });
    var psForm = el('proxy-server-form');
    if (psForm) {
      psForm.addEventListener('input', onProxyServerFormInput);
      psForm.addEventListener('change', onProxyServerFormInput);
    }
    bindClick('btn-ps-country', function () { togglePsCountryPanel(); });
    bindClick('btn-ps-country-all', psSelectAllCountries);
    bindClick('btn-ps-country-clear', psClearCountries);
    bindClick('btn-ps-country-apply', function () { applyPsCountryFilter(el('btn-ps-country-apply')); });
    var psCountryOptions = el('ps-country-options');
    if (psCountryOptions) psCountryOptions.addEventListener('change', onPsCountryOptionChange);
    document.addEventListener('click', function (event) {
      var wrap = el('proxy-server-country-filter');
      var panel = el('ps-country-panel');
      if (!wrap || !panel || panel.classList.contains('hidden')) return;
      if (wrap.contains(event.target)) return;
      togglePsCountryPanel(false);
    });

    var logType = el('log-type');
    if (logType) {
      logType.addEventListener('change', function () {
        state.logs.type = logType.value;
        loadLogs();
      });
    }
    var logLines = el('log-lines');
    if (logLines) {
      logLines.addEventListener('change', function () {
        var lines = toNum(logLines.value);
        state.logs.lines = isFinite(lines) ? lines : 200;
        loadLogs();
      });
    }
    var logKeyword = el('log-keyword');
    if (logKeyword) {
      logKeyword.addEventListener('input', debounce(function () {
        state.logs.keyword = String(logKeyword.value || '').trim();
        loadLogs();
      }, 350));
    }
    var logAuto = el('log-auto');
    if (logAuto) logAuto.addEventListener('change', syncLogAutoPoller);
    bindClick('btn-log-refresh', function () { loadLogs(); });
    var logFiles = el('log-files');
    if (logFiles) logFiles.addEventListener('click', onLogFilesClick);

    document.addEventListener('visibilitychange', function () {
      if (!state.authenticated) return;
      if (pageVisible()) {
        runPollersNow();
        loadHealth();
      }
    });
  }

  function readVersionPlaceholder() {
    var node = el('topbar-version');
    if (!node) return '';
    var text = String(node.textContent || '').trim();
    if (!text || text.indexOf('{{') >= 0) return '';
    return text.replace(/^v/i, '').trim();
  }

  async function bootstrap() {
    bindEvents();
    var placeholderVersion = readVersionPlaceholder();
    if (placeholderVersion) setVersion(placeholderVersion);
    try {
      var result = await api('/session', { silent: true, keep401: true });
      var data = result.data || {};
      if (data.authenticated) {
        state.authenticated = true;
        state.csrf = data.csrf || null;
        state.username = data.username || '';
        if (data.version) setVersion(data.version);
        enterApp();
        return;
      }
    } catch (err) {
      if (err && err.status !== 401) {
        toast('无法连接管理接口：' + (err.message || '未知错误'), 'error', 5000);
      }
    }
    showLoginView();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bootstrap);
  } else {
    bootstrap();
  }

}());
