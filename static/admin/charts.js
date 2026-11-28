/*!
 * charts.js — ProxyPool 管理后台自研图表库（Canvas 2D，零外部依赖）
 * 全局导出 window.PPCharts，API 契约见 docs/ADMIN_API.md §9.1
 * 支持：line / bar / stackedBar / donut / gauge / sparkline / lifecycle
 * 特性：devicePixelRatio 适配、ResizeObserver 自适应、hover tooltip、
 *       网格/坐标轴/图例、空数据占位、深色配色（读取 CSS 变量）
 */
(function (global) {
  'use strict';

  var PALETTE = [
    '#4f8cff', '#3ddc97', '#ffb547', '#ff6b6b', '#a78bfa',
    '#22d3ee', '#fb7185', '#facc15', '#60a5fa', '#34d399'
  ];
  var FONT_STACK = '"Segoe UI", "Microsoft YaHei", "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", sans-serif';
  var STYLE_ID = 'pp-charts-style';
  var instances = new Set();
  var instancesByEl = new WeakMap();

  /* ==================== 主题与内置样式 ==================== */

  function readVar(name, fallback) {
    try {
      var value = global.getComputedStyle(document.documentElement).getPropertyValue(name);
      value = value ? String(value).trim() : '';
      return value || fallback;
    } catch (err) {
      return fallback;
    }
  }

  function theme() {
    var colors = [];
    for (var i = 1; i <= 10; i += 1) {
      colors.push(readVar('--chart-' + i, PALETTE[(i - 1) % PALETTE.length]));
    }
    return {
      colors: colors,
      text: readVar('--text-dim', '#93a4bd'),
      textStrong: readVar('--text', '#e6edf7'),
      grid: readVar('--chart-grid', 'rgba(148,163,184,0.16)'),
      axis: readVar('--chart-axis', 'rgba(148,163,184,0.40)'),
      axis2: readVar('--chart-axis-2', 'rgba(167,139,250,0.65)'),
      track: readVar('--chart-track', 'rgba(148,163,184,0.18)'),
      empty: readVar('--text-faint', '#64748b'),
      bg: readVar('--bg', '#0b1020')
    };
  }

  function ensureStyles() {
    if (document.querySelector('#' + STYLE_ID)) return;
    var style = document.createElement('style');
    style.id = STYLE_ID;
    style.textContent =
      '.pp-chart{position:relative;overflow:hidden;}' +
      '.pp-canvas{display:block;position:absolute;left:0;top:0;}' +
      '.pp-tooltip{position:absolute;z-index:30;pointer-events:none;min-width:90px;max-width:260px;' +
      'padding:7px 9px;border-radius:8px;border:1px solid rgba(148,163,184,0.24);' +
      'background:rgba(10,16,30,0.95);color:#e6edf7;font-size:12px;line-height:1.5;' +
      'box-shadow:0 10px 28px rgba(0,0,0,0.4);}' +
      '.pp-tip-title{font-size:11px;color:#93a4bd;margin-bottom:4px;white-space:nowrap;}' +
      '.pp-tip-row{display:flex;align-items:center;gap:6px;white-space:nowrap;}' +
      '.pp-tip-dot{width:7px;height:7px;border-radius:2px;flex:0 0 auto;}' +
      '.pp-tip-name{color:#93a4bd;}' +
      '.pp-tip-val{margin-left:auto;padding-left:12px;color:#e6edf7;font-weight:600;' +
      'font-variant-numeric:tabular-nums;}';
    document.head.appendChild(style);
  }

  /* ==================== 数值与通用工具 ==================== */

  function isNum(value) {
    if (value === null || value === undefined || value === '' || typeof value === 'boolean') return false;
    return isFinite(Number(value));
  }

  function numOrNull(value) {
    return isNum(value) ? Number(value) : null;
  }

  function clamp(value, min, max) {
    return Math.max(min, Math.min(max, value));
  }

  function trimFixed(number, digits) {
    var text = Number(number).toFixed(digits);
    if (text.indexOf('.') >= 0) {
      text = text.replace(/0+$/, '').replace(/\.$/, '');
    }
    return text;
  }

  function compactNumber(value) {
    var number = Number(value);
    if (!isFinite(number)) return '--';
    var abs = Math.abs(number);
    if (abs >= 1e8) return trimFixed(number / 1e8, 2) + '亿';
    if (abs >= 1e4) return trimFixed(number / 1e4, 2) + '万';
    if (abs >= 1e3) return trimFixed(number / 1e3, 1) + 'k';
    if (Number.isInteger(number)) return String(number);
    return trimFixed(number, 2);
  }

  function escapeHtml(value) {
    return String(value === null || value === undefined ? '' : value).replace(/[&<>"']/g, function (ch) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch];
    });
  }

  function colorWithAlpha(color, alpha) {
    color = String(color === null || color === undefined ? '' : color);
    var hex = /^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/.exec(color);
    if (hex) {
      var raw = hex[1];
      if (raw.length === 3) raw = raw[0] + raw[0] + raw[1] + raw[1] + raw[2] + raw[2];
      var r = parseInt(raw.slice(0, 2), 16);
      var g = parseInt(raw.slice(2, 4), 16);
      var b = parseInt(raw.slice(4, 6), 16);
      return 'rgba(' + r + ',' + g + ',' + b + ',' + alpha + ')';
    }
    var rgba = /^rgba?\(([^)]+)\)$/i.exec(color);
    if (rgba) {
      var parts = rgba[1].split(',').slice(0, 3).join(',');
      return 'rgba(' + parts + ',' + alpha + ')';
    }
    return color;
  }

  function roundRect(ctx, x, y, width, height, radius) {
    var w = Math.abs(width);
    var h = Math.abs(height);
    var x0 = Math.min(x, x + width);
    var y0 = Math.min(y, y + height);
    var r = Math.max(0, Math.min(radius || 0, w / 2, h / 2));
    ctx.beginPath();
    ctx.moveTo(x0 + r, y0);
    ctx.lineTo(x0 + w - r, y0);
    ctx.quadraticCurveTo(x0 + w, y0, x0 + w, y0 + r);
    ctx.lineTo(x0 + w, y0 + h - r);
    ctx.quadraticCurveTo(x0 + w, y0 + h, x0 + w - r, y0 + h);
    ctx.lineTo(x0 + r, y0 + h);
    ctx.quadraticCurveTo(x0, y0 + h, x0, y0 + h - r);
    ctx.lineTo(x0, y0 + r);
    ctx.quadraticCurveTo(x0, y0, x0 + r, y0);
    ctx.closePath();
  }

  function truncateText(ctx, text, maxWidth) {
    text = String(text === null || text === undefined ? '' : text);
    if (!maxWidth || maxWidth <= 0 || ctx.measureText(text).width <= maxWidth) return text;
    var low = 0;
    var high = text.length;
    while (low < high) {
      var mid = Math.ceil((low + high) / 2);
      if (ctx.measureText(text.slice(0, mid) + '…').width <= maxWidth) low = mid;
      else high = mid - 1;
    }
    return text.slice(0, low) + '…';
  }

  function formatValue(value, formatter) {
    if (typeof formatter === 'function') {
      try {
        var out = formatter(value);
        return out === null || out === undefined ? '--' : String(out);
      } catch (err) {
        return compactNumber(value);
      }
    }
    return compactNumber(value);
  }

  function setFont(ctx, size, weight) {
    ctx.font = (weight || 'normal') + ' ' + size + 'px ' + FONT_STACK;
  }

  function niceScale(minIn, maxIn, tickCount) {
    var min = Number(minIn);
    var max = Number(maxIn);
    if (!isFinite(min) || !isFinite(max)) { min = 0; max = 1; }
    if (min > max) { var swap = min; min = max; max = swap; }
    if (min === max) {
      if (max > 0) min = 0;
      else if (max < 0) max = 0;
      else max = 1;
    }
    var count = clamp(Math.round(tickCount || 5), 2, 8);
    var step = (max - min) / (count - 1);
    if (!isFinite(step) || step <= 0) step = 1;
    var magnitude = Math.pow(10, Math.floor(Math.log(step) / Math.LN10));
    if (!isFinite(magnitude) || magnitude <= 0) magnitude = 1;
    var norm = step / magnitude;
    var mult = 10;
    if (norm <= 1) mult = 1;
    else if (norm <= 2) mult = 2;
    else if (norm <= 2.5) mult = 2.5;
    else if (norm <= 5) mult = 5;
    step = mult * magnitude;
    var niceMin = Math.floor(min / step) * step;
    var niceMax = Math.ceil(max / step) * step;
    var decimals = clamp(Math.ceil(-Math.log(step) / Math.LN10) + 1, 0, 6);
    var ticks = [];
    var cursor = niceMin;
    for (var guard = 0; guard < 80 && cursor <= niceMax + step * 0.5; guard += 1) {
      ticks.push(Number(cursor.toFixed(decimals)));
      cursor += step;
    }
    if (!ticks.length) ticks = [niceMin, niceMax];
    return { min: niceMin, max: niceMax, step: step, ticks: ticks };
  }

  function buildScale(values, beginAtZero, tickCount) {
    var min = Infinity;
    var max = -Infinity;
    for (var i = 0; i < values.length; i += 1) {
      var value = numOrNull(values[i]);
      if (value === null) continue;
      if (value < min) min = value;
      if (value > max) max = value;
    }
    if (!isFinite(min) || !isFinite(max)) return niceScale(0, 1, tickCount);
    if (beginAtZero !== false) {
      min = Math.min(min, 0);
      max = Math.max(max, 0);
    } else {
      var pad = (max - min) * 0.08;
      if (!isFinite(pad) || pad <= 0) pad = Math.abs(max) * 0.08 || 1;
      min -= pad;
      max += pad;
    }
    return niceScale(min, max, tickCount);
  }

  /* ==================== Tooltip ==================== */

  function showTooltip(inst, html, x, y) {
    var tip = inst.tip;
    if (!tip) return;
    tip.innerHTML = html;
    tip.style.display = 'block';
    var width = tip.offsetWidth || 120;
    var height = tip.offsetHeight || 40;
    var left = x + 14;
    var top = y + 14;
    if (left + width > inst.w - 4) left = x - width - 14;
    if (left < 4) left = 4;
    if (top + height > inst.h - 4) top = y - height - 14;
    if (top < 4) top = 4;
    tip.style.left = Math.round(left) + 'px';
    tip.style.top = Math.round(top) + 'px';
  }

  function hideTooltip(inst) {
    if (inst.tip) inst.tip.style.display = 'none';
  }

  function tooltipHtml(title, rows) {
    var html = '<div class="pp-tip-title">' + escapeHtml(title) + '</div>';
    for (var i = 0; i < rows.length; i += 1) {
      var row = rows[i] || {};
      html += '<div class="pp-tip-row">' +
        '<span class="pp-tip-dot" style="background:' + escapeHtml(row.color || PALETTE[0]) + '"></span>' +
        '<span class="pp-tip-name">' + escapeHtml(row.name) + '</span>' +
        '<span class="pp-tip-val">' + escapeHtml(row.value) + '</span></div>';
    }
    return html;
  }

  /* ==================== 图例 ==================== */

  function measureLegend(ctx, items, maxWidth) {
    var result = { items: [], rows: 0, height: 0 };
    if (!items.length) return result;
    ctx.save();
    setFont(ctx, 11);
    var gap = 14;
    var rowHeight = 16;
    var available = Math.max(40, maxWidth);
    var x = 0;
    var row = 0;
    var displayItems = [];
    for (var i = 0; i < items.length; i += 1) {
      var name = String(items[i].name === null || items[i].name === undefined ? '' : items[i].name);
      var textWidth = ctx.measureText(name).width;
      if (textWidth > available - 24) {
        name = truncateText(ctx, name, available - 24);
        textWidth = ctx.measureText(name).width;
      }
      var width = textWidth + 16;
      if (x > 0 && x + width > available) { x = 0; row += 1; }
      displayItems.push({ x: x, y: row * rowHeight, label: name, color: items[i].color });
      x += width + gap;
    }
    ctx.restore();
    result.items = displayItems;
    result.rows = row + 1;
    result.height = result.rows * rowHeight + 2;
    return result;
  }

  function drawLegend(ctx, legend, left, top) {
    if (!legend || !legend.items.length) return;
    var t = theme();
    ctx.save();
    setFont(ctx, 11);
    ctx.textAlign = 'left';
    ctx.textBaseline = 'middle';
    for (var i = 0; i < legend.items.length; i += 1) {
      var item = legend.items[i];
      var y = top + item.y + 8;
      ctx.fillStyle = item.color;
      roundRect(ctx, left + item.x, y - 4, 8, 8, 2);
      ctx.fill();
      ctx.fillStyle = t.text;
      ctx.fillText(item.label, left + item.x + 13, y);
    }
    ctx.restore();
  }

  /* ==================== 空数据 ==================== */

  function drawEmpty(inst, text) {
    inst.hits = [];
    inst.hitTest = null;
    inst.canvas.style.cursor = 'default';
    if (!inst.w || !inst.h) return;
    setFont(inst.ctx, 13);
    inst.ctx.fillStyle = theme().empty;
    inst.ctx.textAlign = 'center';
    inst.ctx.textBaseline = 'middle';
    inst.ctx.fillText(String(text || '暂无数据'), inst.w / 2, inst.h / 2);
  }

  /* ==================== 尺寸与画布 ==================== */

  function fit(inst) {
    var el = inst.el;
    var rect = el.getBoundingClientRect ? el.getBoundingClientRect() : null;
    var width = Math.floor((rect && rect.width) || el.clientWidth || 0);
    var height = Math.floor((rect && rect.height) || el.clientHeight || 0);
    if (!width) return false;
    if (!height) {
      height = Math.floor(inst.opts.height || 200);
      el.style.height = height + 'px';
    }
    if (!width || !height) return false;
    var dpr = Math.min(global.devicePixelRatio || 1, 2.5);
    var pixelWidth = Math.max(1, Math.round(width * dpr));
    var pixelHeight = Math.max(1, Math.round(height * dpr));
    if (inst.canvas.width !== pixelWidth || inst.canvas.height !== pixelHeight) {
      inst.canvas.width = pixelWidth;
      inst.canvas.height = pixelHeight;
    }
    inst.canvas.style.width = width + 'px';
    inst.canvas.style.height = height + 'px';
    inst.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    inst.ctx.clearRect(0, 0, width, height);
    inst.w = width;
    inst.h = height;
    inst.dpr = dpr;
    return true;
  }

  function createChart(el, opts, renderer) {
    if (!el || typeof el.appendChild !== 'function') return null;
    ensureStyles();
    var previous = instancesByEl.get(el);
    if (previous) previous.destroy();

    el.classList.add('pp-chart');
    var computed = null;
    try { computed = global.getComputedStyle(el); } catch (err) { computed = null; }
    if (computed && computed.position === 'static') el.style.position = 'relative';
    if (opts && opts.height) el.style.height = opts.height + 'px';
    el.innerHTML = '';

    var canvas = document.createElement('canvas');
    canvas.className = 'pp-canvas';
    el.appendChild(canvas);

    var tip = document.createElement('div');
    tip.className = 'pp-tooltip';
    tip.style.display = 'none';
    el.appendChild(tip);

    var inst = {
      el: el,
      canvas: canvas,
      ctx: canvas.getContext('2d'),
      tip: tip,
      opts: opts || {},
      w: 0,
      h: 0,
      dpr: 1,
      hits: [],
      hitTest: null,
      hoverKey: null,
      rafId: 0,
      destroyed: false,
      render: function () {
        if (inst.destroyed) return;
        renderer(inst);
      },
      destroy: function () {
        if (inst.destroyed) return;
        inst.destroyed = true;
        if (inst.rafId) global.cancelAnimationFrame(inst.rafId);
        if (inst.observer) inst.observer.disconnect();
        global.removeEventListener('resize', inst.schedule);
        canvas.removeEventListener('mousemove', inst.onMove);
        canvas.removeEventListener('mouseleave', inst.onLeave);
        instancesByEl.delete(el);
        instances.delete(inst);
        if (tip.parentNode) tip.parentNode.removeChild(tip);
        if (canvas.parentNode) canvas.parentNode.removeChild(canvas);
        el.classList.remove('pp-chart');
      }
    };

    inst.schedule = function () {
      if (inst.destroyed || inst.rafId) return;
      inst.rafId = global.requestAnimationFrame(function () {
        inst.rafId = 0;
        inst.render();
      });
    };

    inst.onMove = function (event) {
      if (!inst.hitTest) { hideTooltip(inst); return; }
      var rect = canvas.getBoundingClientRect();
      var x = event.clientX - rect.left;
      var y = event.clientY - rect.top;
      var hit = null;
      try { hit = inst.hitTest(x, y); } catch (err) { hit = null; }
      if (!hit) {
        hideTooltip(inst);
        if (inst.hoverKey !== null) { inst.hoverKey = null; inst.render(); }
        return;
      }
      if (hit.key !== inst.hoverKey) {
        inst.hoverKey = hit.key;
        inst.render();
      }
      showTooltip(inst, hit.html, x, y);
    };

    inst.onLeave = function () {
      hideTooltip(inst);
      if (inst.hoverKey !== null) { inst.hoverKey = null; inst.render(); }
    };

    canvas.addEventListener('mousemove', inst.onMove);
    canvas.addEventListener('mouseleave', inst.onLeave);

    if (typeof global.ResizeObserver === 'function') {
      inst.observer = new global.ResizeObserver(function () { inst.schedule(); });
      try { inst.observer.observe(el); } catch (err) { inst.observer = null; }
    }
    global.addEventListener('resize', inst.schedule);

    instances.add(inst);
    instancesByEl.set(el, inst);
    inst.render();
    return inst;
  }

  function destroyChart(el) {
    var inst = instancesByEl.get(el);
    if (inst) inst.destroy();
  }

  /* ==================== 折线 / 面积图 ==================== */

  function renderLine(inst) {
    if (!fit(inst)) return;
    var opts = inst.opts || {};
    var ctx = inst.ctx;
    var W = inst.w;
    var H = inst.h;
    var t = theme();
    var labels = Array.isArray(opts.labels) ? opts.labels : [];
    var rawSeries = Array.isArray(opts.series) ? opts.series : [];
    var series = rawSeries.map(function (item, index) {
      item = item || {};
      return {
        name: item.name === null || item.name === undefined ? '系列 ' + (index + 1) : String(item.name),
        color: item.color || t.colors[index % t.colors.length],
        axis: item.axis === 'right' ? 'right' : 'left',
        data: Array.isArray(item.data) ? item.data.map(numOrNull) : []
      };
    });

    var count = labels.length;
    for (var si = 0; si < series.length; si += 1) count = Math.max(count, series[si].data.length);
    var labelList = [];
    for (var li = 0; li < count; li += 1) {
      var rawLabel = labels[li];
      labelList.push(rawLabel === null || rawLabel === undefined ? '' : String(rawLabel));
    }
    var hasValue = series.some(function (item) {
      return item.data.some(function (value) { return value !== null; });
    });
    if (!count || !series.length || !hasValue) { drawEmpty(inst); return; }

    var formatter = typeof opts.yFormatter === 'function' ? opts.yFormatter : null;
    var hasRight = series.some(function (item) { return item.axis === 'right'; });
    var leftValues = [];
    var rightValues = [];
    series.forEach(function (item) {
      var bucket = item.axis === 'right' ? rightValues : leftValues;
      item.data.forEach(function (value) { if (value !== null) bucket.push(value); });
    });

    var tickGuess = clamp(Math.floor((H - 64) / 38), 2, 6);
    var leftScale = buildScale(leftValues, opts.beginAtZero !== false, tickGuess);
    var rightScale = hasRight ? buildScale(rightValues, true, tickGuess) : null;

    var showLegend = opts.legend !== false && series.length > 0;
    var legend = showLegend ? measureLegend(ctx, series.map(function (item) {
      return { name: item.name, color: item.color };
    }), W - 20) : null;
    var legendHeight = legend ? legend.height : 0;

    setFont(ctx, 11);
    var leftLabelWidth = 0;
    leftScale.ticks.forEach(function (value) {
      leftLabelWidth = Math.max(leftLabelWidth, ctx.measureText(formatValue(value, formatter)).width);
    });
    var rightLabelWidth = 0;
    if (rightScale) {
      rightScale.ticks.forEach(function (value) {
        rightLabelWidth = Math.max(rightLabelWidth, ctx.measureText(formatValue(value, formatter)).width);
      });
    }
    var padLeft = clamp(Math.ceil(leftLabelWidth) + 14, 30, Math.max(34, W * 0.3));
    var padRight = hasRight ? clamp(Math.ceil(rightLabelWidth) + 14, 28, Math.max(30, W * 0.26)) : 12;
    var padTop = legendHeight + 12;
    var padBottom = 24;
    var plotWidth = Math.max(12, W - padLeft - padRight);
    var plotHeight = Math.max(12, H - padTop - padBottom);

    var leftMin = leftScale.min;
    var leftRange = (leftScale.max - leftScale.min) || 1;
    function yLeft(value) { return padTop + plotHeight - ((value - leftMin) / leftRange) * plotHeight; }
    var rightMin = rightScale ? rightScale.min : 0;
    var rightRange = rightScale ? ((rightScale.max - rightScale.min) || 1) : 1;
    function yRight(value) { return padTop + plotHeight - ((value - rightMin) / rightRange) * plotHeight; }
    function xAt(index) {
      if (count <= 1) return padLeft + plotWidth / 2;
      return padLeft + (plotWidth * index) / (count - 1);
    }

    /* 网格 + Y 轴 */
    ctx.save();
    ctx.lineWidth = 1;
    ctx.strokeStyle = t.grid;
    leftScale.ticks.forEach(function (value) {
      var y = Math.round(yLeft(value)) + 0.5;
      ctx.beginPath();
      ctx.moveTo(padLeft, y);
      ctx.lineTo(padLeft + plotWidth, y);
      ctx.stroke();
    });
    setFont(ctx, 11);
    ctx.textBaseline = 'middle';
    ctx.fillStyle = t.text;
    ctx.textAlign = 'right';
    leftScale.ticks.forEach(function (value) {
      ctx.fillText(formatValue(value, formatter), padLeft - 8, yLeft(value));
    });
    if (rightScale) {
      ctx.fillStyle = t.axis2;
      ctx.textAlign = 'left';
      rightScale.ticks.forEach(function (value) {
        ctx.fillText(formatValue(value, formatter), padLeft + plotWidth + 8, yRight(value));
      });
    }
    ctx.strokeStyle = t.axis;
    ctx.beginPath();
    ctx.moveTo(padLeft + 0.5, padTop);
    ctx.lineTo(padLeft + 0.5, padTop + plotHeight + 0.5);
    ctx.lineTo(padLeft + plotWidth, padTop + plotHeight + 0.5);
    ctx.stroke();
    ctx.restore();

    /* X 轴标签（过密自动跳帧） */
    var maxTicks = Math.max(2, Math.floor(plotWidth / 76));
    var tickStep = Math.max(1, Math.ceil(count / maxTicks));
    ctx.save();
    setFont(ctx, 11);
    ctx.fillStyle = t.text;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'top';
    for (var xi = 0; xi < count; xi += tickStep) {
      if (!labelList[xi]) continue;
      ctx.fillText(labelList[xi], xAt(xi), padTop + plotHeight + 8);
    }
    ctx.restore();

    /* 折线 / 面积 */
    series.forEach(function (item) {
      var yOf = item.axis === 'right' ? yRight : yLeft;
      var points = [];
      for (var i = 0; i < count; i += 1) {
        var value = i < item.data.length ? item.data[i] : null;
        points.push(value === null ? null : { x: xAt(i), y: yOf(value), value: value });
      }
      var segments = [];
      var current = null;
      points.forEach(function (point) {
        if (point) {
          if (!current) { current = []; segments.push(current); }
          current.push(point);
        } else {
          current = null;
        }
      });
      if (opts.area) {
        segments.forEach(function (segment) {
          if (segment.length < 2) return;
          ctx.beginPath();
          ctx.moveTo(segment[0].x, padTop + plotHeight);
          segment.forEach(function (point) { ctx.lineTo(point.x, point.y); });
          ctx.lineTo(segment[segment.length - 1].x, padTop + plotHeight);
          ctx.closePath();
          var gradient = ctx.createLinearGradient(0, padTop, 0, padTop + plotHeight);
          gradient.addColorStop(0, colorWithAlpha(item.color, 0.3));
          gradient.addColorStop(1, colorWithAlpha(item.color, 0.02));
          ctx.fillStyle = gradient;
          ctx.fill();
        });
      }
      ctx.save();
      ctx.strokeStyle = item.color;
      ctx.lineWidth = opts.lineWidth || 2;
      ctx.lineJoin = 'round';
      ctx.lineCap = 'round';
      segments.forEach(function (segment) {
        if (segment.length === 1) {
          ctx.fillStyle = item.color;
          ctx.beginPath();
          ctx.arc(segment[0].x, segment[0].y, 2, 0, Math.PI * 2);
          ctx.fill();
          return;
        }
        ctx.beginPath();
        segment.forEach(function (point, index) {
          if (index === 0) ctx.moveTo(point.x, point.y);
          else ctx.lineTo(point.x, point.y);
        });
        ctx.stroke();
      });
      ctx.restore();
    });

    /* 悬停竖线与高亮点 */
    var hoverIndex = typeof inst.hoverKey === 'number' ? inst.hoverKey : -1;
    if (hoverIndex >= 0 && hoverIndex < count) {
      var hoverX = Math.round(xAt(hoverIndex)) + 0.5;
      ctx.save();
      ctx.strokeStyle = colorWithAlpha(t.text, 0.4);
      ctx.setLineDash([4, 4]);
      ctx.beginPath();
      ctx.moveTo(hoverX, padTop);
      ctx.lineTo(hoverX, padTop + plotHeight + 4);
      ctx.stroke();
      ctx.restore();
      series.forEach(function (item) {
        var value = hoverIndex < item.data.length ? item.data[hoverIndex] : null;
        if (value === null) return;
        var yOf = item.axis === 'right' ? yRight : yLeft;
        ctx.beginPath();
        ctx.arc(xAt(hoverIndex), yOf(value), 3.6, 0, Math.PI * 2);
        ctx.fillStyle = item.color;
        ctx.fill();
        ctx.strokeStyle = t.bg;
        ctx.lineWidth = 2;
        ctx.stroke();
      });
    }

    if (legend) drawLegend(ctx, legend, 10, 6);

    /* 命中检测 + tooltip */
    var stepX = count > 1 ? plotWidth / (count - 1) : 0;
    function tipFor(index) {
      var title = labelList[index] || ('第 ' + (index + 1) + ' 点');
      var rows = series.map(function (item) {
        var value = index < item.data.length ? item.data[index] : null;
        return {
          name: item.name,
          color: item.color,
          value: value === null ? '--' : formatValue(value, formatter)
        };
      });
      return tooltipHtml(title, rows);
    }
    inst.hits = [];
    inst.hitTest = function (mouseX, mouseY) {
      if (mouseX < padLeft - 4 || mouseX > padLeft + plotWidth + 4) return null;
      if (mouseY < padTop || mouseY > padTop + plotHeight) return null;
      var index = count <= 1 ? 0 : Math.round((mouseX - padLeft) / stepX);
      index = clamp(index, 0, count - 1);
      return { key: index, html: tipFor(index) };
    };
  }

  /* ==================== 柱状图（垂直 / 水平） ==================== */

  function renderBar(inst) {
    if (!fit(inst)) return;
    var opts = inst.opts || {};
    var ctx = inst.ctx;
    var W = inst.w;
    var H = inst.h;
    var t = theme();
    var rawItems = Array.isArray(opts.items) ? opts.items : [];
    var items = rawItems.map(function (item, index) {
      item = item || {};
      return {
        name: item.name === null || item.name === undefined ? '#' + (index + 1) : String(item.name),
        value: numOrNull(item.value),
        color: item.color || t.colors[index % t.colors.length]
      };
    });
    var hasValue = items.some(function (item) { return item.value !== null; });
    if (!items.length || !hasValue) { drawEmpty(inst); return; }
    var formatter = typeof opts.yFormatter === 'function' ? opts.yFormatter : null;
    var hover = typeof inst.hoverKey === 'number' ? inst.hoverKey : -1;
    inst.hits = [];
    if (opts.horizontal) drawHorizontalBar(inst, items, formatter, hover, t);
    else drawVerticalBar(inst, items, formatter, hover, t);
  }

  function drawVerticalBar(inst, items, formatter, hover, t) {
    var ctx = inst.ctx;
    var W = inst.w;
    var H = inst.h;
    var tickGuess = clamp(Math.floor((H - 70) / 38), 2, 6);
    var scale = buildScale(items.map(function (item) { return item.value; }), true, tickGuess);
    setFont(ctx, 11);
    var labelWidth = 0;
    scale.ticks.forEach(function (value) {
      labelWidth = Math.max(labelWidth, ctx.measureText(formatValue(value, formatter)).width);
    });
    var padLeft = clamp(Math.ceil(labelWidth) + 12, 26, Math.max(30, W * 0.3));
    var padRight = 10;
    var padTop = 14;
    var padBottom = 30;
    var plotWidth = Math.max(12, W - padLeft - padRight);
    var plotHeight = Math.max(12, H - padTop - padBottom);
    var min = scale.min;
    var range = (scale.max - scale.min) || 1;
    function yOf(value) { return padTop + plotHeight - ((value - min) / range) * plotHeight; }

    ctx.save();
    ctx.strokeStyle = t.grid;
    ctx.lineWidth = 1;
    scale.ticks.forEach(function (value) {
      var y = Math.round(yOf(value)) + 0.5;
      ctx.beginPath();
      ctx.moveTo(padLeft, y);
      ctx.lineTo(padLeft + plotWidth, y);
      ctx.stroke();
    });
    setFont(ctx, 11);
    ctx.fillStyle = t.text;
    ctx.textAlign = 'right';
    ctx.textBaseline = 'middle';
    scale.ticks.forEach(function (value) {
      ctx.fillText(formatValue(value, formatter), padLeft - 8, yOf(value));
    });
    ctx.restore();

    var bandWidth = plotWidth / items.length;
    var barWidth = Math.max(4, Math.min(46, bandWidth * 0.6));
    var baseline = yOf(Math.max(0, min));
    items.forEach(function (item, index) {
      var bandLeft = padLeft + index * bandWidth;
      var centerX = bandLeft + bandWidth / 2;
      if (item.value !== null) {
        var y = yOf(item.value);
        var top = Math.min(y, baseline);
        var height = Math.max(1, Math.abs(baseline - y));
        ctx.fillStyle = index === hover ? item.color : colorWithAlpha(item.color, 0.85);
        roundRect(ctx, centerX - barWidth / 2, top, barWidth, height, Math.min(4, barWidth / 2));
        ctx.fill();
        if (index === hover) {
          ctx.strokeStyle = t.textStrong;
          ctx.lineWidth = 1;
          ctx.stroke();
        }
        if (bandWidth > 42 && items.length <= 16) {
          setFont(ctx, 10);
          ctx.fillStyle = t.text;
          ctx.textAlign = 'center';
          ctx.textBaseline = 'bottom';
          ctx.fillText(compactNumber(item.value), centerX, top - 3);
        }
      }
      inst.hits.push({
        key: index,
        x: bandLeft,
        y: padTop,
        w: bandWidth,
        h: plotHeight,
        html: tooltipHtml(item.name, [{
          name: '数值',
          color: item.color,
          value: item.value === null ? '--' : formatValue(item.value, formatter)
        }])
      });
    });

    var maxLabels = Math.max(2, Math.floor(plotWidth / 64));
    var labelStep = Math.max(1, Math.ceil(items.length / maxLabels));
    setFont(ctx, 11);
    ctx.fillStyle = t.text;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'top';
    for (var i = 0; i < items.length; i += labelStep) {
      var label = truncateText(ctx, items[i].name, Math.max(20, bandWidth * labelStep - 6));
      ctx.fillText(label, padLeft + i * bandWidth + bandWidth / 2, padTop + plotHeight + 8);
    }

    ctx.save();
    ctx.strokeStyle = t.axis;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(padLeft + 0.5, padTop);
    ctx.lineTo(padLeft + 0.5, padTop + plotHeight + 0.5);
    ctx.lineTo(padLeft + plotWidth, padTop + plotHeight + 0.5);
    ctx.stroke();
    ctx.restore();

    inst.hitTest = function (mouseX, mouseY) {
      if (mouseY < padTop || mouseY > padTop + plotHeight) return null;
      if (mouseX < padLeft || mouseX > padLeft + plotWidth) return null;
      for (var h = 0; h < inst.hits.length; h += 1) {
        var hit = inst.hits[h];
        if (mouseX >= hit.x && mouseX <= hit.x + hit.w) return hit;
      }
      return null;
    };
  }

  function drawHorizontalBar(inst, items, formatter, hover, t) {
    var ctx = inst.ctx;
    var W = inst.w;
    var H = inst.h;
    var tickGuess = clamp(Math.floor((W - 120) / 90), 2, 5);
    var scale = buildScale(items.map(function (item) { return item.value; }), true, tickGuess);
    setFont(ctx, 11);
    var maxNameWidth = 0;
    items.forEach(function (item) {
      maxNameWidth = Math.max(maxNameWidth, Math.min(ctx.measureText(item.name).width, W * 0.34));
    });
    var padLeft = clamp(Math.ceil(maxNameWidth) + 14, 56, Math.max(60, W * 0.42));
    var padRight = 18;
    var padTop = 8;
    var padBottom = 26;
    var plotWidth = Math.max(12, W - padLeft - padRight);
    var plotHeight = Math.max(12, H - padTop - padBottom);
    var min = scale.min;
    var range = (scale.max - scale.min) || 1;
    function xOf(value) { return padLeft + ((value - min) / range) * plotWidth; }

    ctx.save();
    ctx.strokeStyle = t.grid;
    ctx.lineWidth = 1;
    scale.ticks.forEach(function (value) {
      var x = Math.round(xOf(value)) + 0.5;
      ctx.beginPath();
      ctx.moveTo(x, padTop);
      ctx.lineTo(x, padTop + plotHeight);
      ctx.stroke();
    });
    setFont(ctx, 11);
    ctx.fillStyle = t.text;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'top';
    scale.ticks.forEach(function (value) {
      ctx.fillText(formatValue(value, formatter), xOf(value), padTop + plotHeight + 8);
    });
    ctx.restore();

    var bandHeight = plotHeight / items.length;
    var barHeight = Math.max(4, Math.min(22, bandHeight * 0.6));
    var zeroX = xOf(Math.max(0, min));
    items.forEach(function (item, index) {
      var bandTop = padTop + index * bandHeight;
      var centerY = bandTop + bandHeight / 2;
      if (item.value !== null) {
        var x = xOf(item.value);
        var left = Math.min(x, zeroX);
        var width = Math.max(1, Math.abs(x - zeroX));
        ctx.fillStyle = index === hover ? item.color : colorWithAlpha(item.color, 0.85);
        roundRect(ctx, left, centerY - barHeight / 2, width, barHeight, Math.min(4, barHeight / 2));
        ctx.fill();
        if (index === hover) {
          ctx.strokeStyle = t.textStrong;
          ctx.lineWidth = 1;
          ctx.stroke();
        }
        if (width > 30 && left + width + 70 < W) {
          setFont(ctx, 10);
          ctx.fillStyle = t.text;
          ctx.textAlign = 'left';
          ctx.textBaseline = 'middle';
          ctx.fillText(compactNumber(item.value), left + width + 6, centerY);
        }
      }
      inst.hits.push({
        key: index,
        x: padLeft,
        y: bandTop,
        w: plotWidth,
        h: bandHeight,
        html: tooltipHtml(item.name, [{
          name: '数值',
          color: item.color,
          value: item.value === null ? '--' : formatValue(item.value, formatter)
        }])
      });
    });

    setFont(ctx, 11);
    ctx.fillStyle = t.text;
    ctx.textAlign = 'right';
    ctx.textBaseline = 'middle';
    items.forEach(function (item, index) {
      var centerY = padTop + index * bandHeight + bandHeight / 2;
      var label = truncateText(ctx, item.name, padLeft - 18);
      ctx.fillText(label, padLeft - 8, centerY);
    });

    ctx.save();
    ctx.strokeStyle = t.axis;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(padLeft + 0.5, padTop);
    ctx.lineTo(padLeft + 0.5, padTop + plotHeight + 0.5);
    ctx.lineTo(padLeft + plotWidth, padTop + plotHeight + 0.5);
    ctx.stroke();
    ctx.restore();

    inst.hitTest = function (mouseX, mouseY) {
      if (mouseY < padTop || mouseY > padTop + plotHeight) return null;
      for (var h = 0; h < inst.hits.length; h += 1) {
        var hit = inst.hits[h];
        if (mouseY >= hit.y && mouseY <= hit.y + hit.h) {
          if (mouseX >= hit.x && mouseX <= hit.x + hit.w + 2) return hit;
        }
      }
      return null;
    };
  }

  /* ==================== 堆叠柱状图 ==================== */

  function renderStackedBar(inst) {
    if (!fit(inst)) return;
    var opts = inst.opts || {};
    var ctx = inst.ctx;
    var W = inst.w;
    var H = inst.h;
    var t = theme();
    var labels = Array.isArray(opts.labels) ? opts.labels : [];
    var rawSeries = Array.isArray(opts.series) ? opts.series : [];
    var series = rawSeries.map(function (item, index) {
      item = item || {};
      return {
        name: item.name === null || item.name === undefined ? '系列 ' + (index + 1) : String(item.name),
        color: item.color || t.colors[index % t.colors.length],
        data: Array.isArray(item.data) ? item.data.map(numOrNull) : []
      };
    });
    var count = labels.length;
    series.forEach(function (item) { count = Math.max(count, item.data.length); });
    var hasValue = series.some(function (item) {
      return item.data.some(function (value) { return value !== null && value > 0; });
    });
    if (!count || !series.length || !hasValue) { drawEmpty(inst); return; }
    var labelList = [];
    for (var li = 0; li < count; li += 1) {
      labelList.push(labels[li] === null || labels[li] === undefined ? '' : String(labels[li]));
    }
    var formatter = typeof opts.yFormatter === 'function' ? opts.yFormatter : null;
    var totals = [];
    for (var ti = 0; ti < count; ti += 1) {
      var sum = 0;
      series.forEach(function (item) {
        var value = ti < item.data.length ? item.data[ti] : null;
        if (value !== null && value > 0) sum += value;
      });
      totals.push(sum);
    }
    var tickGuess = clamp(Math.floor((H - 70) / 38), 2, 6);
    var scale = buildScale(totals, true, tickGuess);
    var showLegend = opts.legend !== false;
    var legend = showLegend ? measureLegend(ctx, series.map(function (item) {
      return { name: item.name, color: item.color };
    }), W - 20) : null;
    var legendHeight = legend ? legend.height : 0;
    setFont(ctx, 11);
    var labelWidth = 0;
    scale.ticks.forEach(function (value) {
      labelWidth = Math.max(labelWidth, ctx.measureText(formatValue(value, formatter)).width);
    });
    var padLeft = clamp(Math.ceil(labelWidth) + 12, 28, Math.max(32, W * 0.28));
    var padRight = 12;
    var padTop = legendHeight + 12;
    var padBottom = 30;
    var plotWidth = Math.max(12, W - padLeft - padRight);
    var plotHeight = Math.max(12, H - padTop - padBottom);
    var min = scale.min;
    var range = (scale.max - scale.min) || 1;
    function yOf(value) { return padTop + plotHeight - ((value - min) / range) * plotHeight; }
    function xAt(index) { return padLeft + (plotWidth / count) * index; }

    ctx.save();
    ctx.strokeStyle = t.grid;
    ctx.lineWidth = 1;
    scale.ticks.forEach(function (value) {
      var y = Math.round(yOf(value)) + 0.5;
      ctx.beginPath();
      ctx.moveTo(padLeft, y);
      ctx.lineTo(padLeft + plotWidth, y);
      ctx.stroke();
    });
    setFont(ctx, 11);
    ctx.fillStyle = t.text;
    ctx.textAlign = 'right';
    ctx.textBaseline = 'middle';
    scale.ticks.forEach(function (value) {
      ctx.fillText(formatValue(value, formatter), padLeft - 8, yOf(value));
    });
    ctx.restore();

    var bandWidth = plotWidth / count;
    var barWidth = Math.max(4, Math.min(44, bandWidth * 0.62));
    var hover = typeof inst.hoverKey === 'number' ? inst.hoverKey : -1;
    var baseline = yOf(Math.max(0, min));
    for (var i = 0; i < count; i += 1) {
      var centerX = xAt(i) + bandWidth / 2;
      var cumulative = 0;
      for (var si = 0; si < series.length; si += 1) {
        var item = series[si];
        var value = i < item.data.length ? item.data[i] : null;
        if (value === null || value <= 0) continue;
        var yFrom = yOf(cumulative);
        cumulative += value;
        var yTo = yOf(cumulative);
        var top = Math.min(yFrom, yTo);
        var height = Math.max(1, Math.abs(yFrom - yTo));
        ctx.fillStyle = i === hover ? item.color : colorWithAlpha(item.color, 0.86);
        roundRect(ctx, centerX - barWidth / 2, top, barWidth, height, 2);
        ctx.fill();
      }
      if (i === hover) {
        ctx.save();
        ctx.strokeStyle = colorWithAlpha(t.textStrong, 0.7);
        ctx.lineWidth = 1;
        roundRect(ctx, centerX - barWidth / 2 - 1, baseline - plotHeight, barWidth + 2, plotHeight, 3);
        ctx.stroke();
        ctx.restore();
      }
      (function (index) {
        var rows = series.map(function (item) {
          var value = index < item.data.length ? item.data[index] : null;
          return {
            name: item.name,
            color: item.color,
            value: value === null ? '--' : formatValue(value, formatter)
          };
        });
        rows.push({ name: '合计', color: t.textStrong, value: formatValue(totals[index], formatter) });
        inst.hits.push({
          key: index,
          x: xAt(index),
          y: padTop,
          w: bandWidth,
          h: plotHeight,
          html: tooltipHtml(labelList[index] || ('第 ' + (index + 1) + ' 组'), rows)
        });
      }(i));
    }

    var maxLabels = Math.max(2, Math.floor(plotWidth / 72));
    var labelStep = Math.max(1, Math.ceil(count / maxLabels));
    setFont(ctx, 11);
    ctx.fillStyle = t.text;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'top';
    for (var xi = 0; xi < count; xi += labelStep) {
      if (!labelList[xi]) continue;
      var label = truncateText(ctx, labelList[xi], Math.max(20, bandWidth * labelStep - 6));
      ctx.fillText(label, xAt(xi) + bandWidth / 2, padTop + plotHeight + 8);
    }

    ctx.save();
    ctx.strokeStyle = t.axis;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(padLeft + 0.5, padTop);
    ctx.lineTo(padLeft + 0.5, padTop + plotHeight + 0.5);
    ctx.lineTo(padLeft + plotWidth, padTop + plotHeight + 0.5);
    ctx.stroke();
    ctx.restore();

    if (legend) drawLegend(ctx, legend, 10, 6);

    inst.hitTest = function (mouseX, mouseY) {
      if (mouseX < padLeft || mouseX > padLeft + plotWidth) return null;
      if (mouseY < padTop || mouseY > padTop + plotHeight) return null;
      for (var h = 0; h < inst.hits.length; h += 1) {
        var hit = inst.hits[h];
        if (mouseX >= hit.x && mouseX <= hit.x + hit.w) return hit;
      }
      return null;
    };
  }

  /* ==================== 环形图 ==================== */

  function renderDonut(inst) {
    if (!fit(inst)) return;
    var opts = inst.opts || {};
    var ctx = inst.ctx;
    var W = inst.w;
    var H = inst.h;
    var t = theme();
    var rawItems = Array.isArray(opts.items) ? opts.items : [];
    var items = [];
    rawItems.forEach(function (item, index) {
      item = item || {};
      var value = numOrNull(item.value);
      if (value === null || value <= 0) return;
      items.push({
        name: item.name === null || item.name === undefined ? '项 ' + (index + 1) : String(item.name),
        value: value,
        color: item.color || t.colors[items.length % t.colors.length]
      });
    });
    var total = 0;
    items.forEach(function (item) { total += item.value; });
    if (!items.length || total <= 0) { drawEmpty(inst); return; }
    var hover = typeof inst.hoverKey === 'number' ? inst.hoverKey : -1;
    var showLegend = opts.legend !== false;
    var legendWidth = showLegend && W >= 300 && H >= 140 ? Math.min(170, W * 0.44) : 0;
    var areaWidth = W - legendWidth;
    var cx = areaWidth / 2;
    var cy = H / 2;
    var radius = Math.max(18, Math.min(areaWidth, H) / 2 - 14);
    var inner = radius * 0.6;
    var startBase = -Math.PI / 2;
    var angleFrom = 0;
    var segments = [];
    items.forEach(function (item, index) {
      var angle = (item.value / total) * Math.PI * 2;
      segments.push({
        index: index,
        from: startBase + angleFrom,
        to: startBase + angleFrom + angle,
        relFrom: angleFrom,
        relTo: angleFrom + angle,
        item: item
      });
      angleFrom += angle;
    });

    segments.forEach(function (segment) {
      var grow = segment.index === hover ? 4 : 0;
      /* 极小的切片不能做固定内缩，否则 end < start 会画出整圈圆弧 */
      var span = segment.to - segment.from;
      var pad = Math.min(0.012, span / 3);
      ctx.beginPath();
      ctx.arc(cx, cy, radius + grow, segment.from + pad, segment.to - pad);
      ctx.arc(cx, cy, inner, segment.to - pad, segment.from + pad, true);
      ctx.closePath();
      ctx.fillStyle = segment.item.color;
      ctx.fill();
    });

    if (opts.centerText) {
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      if (opts.centerText.title !== undefined && opts.centerText.title !== null) {
        setFont(ctx, 11);
        ctx.fillStyle = t.text;
        ctx.fillText(String(opts.centerText.title), cx, cy - 11);
      }
      if (opts.centerText.value !== undefined && opts.centerText.value !== null) {
        setFont(ctx, 17, 'bold');
        ctx.fillStyle = t.textStrong;
        ctx.fillText(String(opts.centerText.value), cx, cy + 7);
      }
    }

    if (legendWidth) {
      var rows = items.length;
      var rowHeight = Math.min(22, (H - 16) / rows);
      var startY = cy - (rows * rowHeight) / 2 + rowHeight / 2;
      items.forEach(function (item, index) {
        var y = startY + index * rowHeight;
        ctx.fillStyle = item.color;
        roundRect(ctx, areaWidth + 6, y - 4, 8, 8, 2);
        ctx.fill();
        setFont(ctx, 11);
        var valueText = compactNumber(item.value);
        var valueWidth = ctx.measureText(valueText).width;
        var name = truncateText(ctx, item.name, Math.max(20, legendWidth - 16 - valueWidth - 22));
        ctx.fillStyle = t.text;
        ctx.textAlign = 'left';
        ctx.textBaseline = 'middle';
        ctx.fillText(name, areaWidth + 19, y);
        ctx.fillStyle = t.textStrong;
        ctx.textAlign = 'right';
        ctx.fillText(valueText, W - 6, y);
      });
    }

    inst.hits = [];
    inst.hitTest = function (mouseX, mouseY) {
      var dx = mouseX - cx;
      var dy = mouseY - cy;
      var distance = Math.sqrt(dx * dx + dy * dy);
      if (distance < inner - 2 || distance > radius + 8) return null;
      var angle = Math.atan2(dy, dx) + Math.PI / 2;
      while (angle < 0) angle += Math.PI * 2;
      while (angle >= Math.PI * 2) angle -= Math.PI * 2;
      for (var i = 0; i < segments.length; i += 1) {
        var segment = segments[i];
        if (angle >= segment.relFrom && angle < segment.relTo) {
          var item = segment.item;
          var percent = total > 0 ? (item.value / total) * 100 : 0;
          return {
            key: segment.index,
            html: tooltipHtml(item.name, [
              { name: '数量', color: item.color, value: compactNumber(item.value) },
              { name: '占比', color: item.color, value: trimFixed(percent, 1) + '%' }
            ])
          };
        }
      }
      return null;
    };
  }

  /* ==================== 仪表盘 ==================== */

  function renderGauge(inst) {
    if (!fit(inst)) return;
    var opts = inst.opts || {};
    var ctx = inst.ctx;
    var W = inst.w;
    var H = inst.h;
    var t = theme();
    var value = Number(opts.value);
    if (!isFinite(value)) value = 0;
    value = clamp(value, 0, 100);
    var color = opts.color;
    if (!color) {
      if (value >= 85) color = '#ff6b6b';
      else if (value >= 70) color = '#ffb547';
      else color = '#3ddc97';
    }
    var cx = W / 2;
    var cy = H * 0.62;
    var radius = Math.max(14, Math.min(W / 2, H * 0.62) - 8);
    var lineWidth = Math.max(6, radius * 0.24);
    var startAngle = Math.PI * 0.75;
    var sweep = Math.PI * 1.5;
    ctx.save();
    ctx.lineCap = 'round';
    ctx.lineWidth = lineWidth;
    ctx.strokeStyle = t.track;
    ctx.beginPath();
    ctx.arc(cx, cy, radius, startAngle, startAngle + sweep);
    ctx.stroke();
    if (value > 0) {
      ctx.strokeStyle = color;
      ctx.beginPath();
      ctx.arc(cx, cy, radius, startAngle, startAngle + sweep * (value / 100));
      ctx.stroke();
    }
    ctx.restore();
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    setFont(ctx, Math.max(13, Math.min(22, radius * 0.5)), 'bold');
    ctx.fillStyle = t.textStrong;
    ctx.fillText(Math.round(value) + '%', cx, cy - 2);
    if (opts.text) {
      setFont(ctx, 10);
      ctx.fillStyle = t.text;
      ctx.fillText(String(opts.text), cx, cy + Math.max(14, radius * 0.44));
    }
    inst.hits = [];
    inst.hitTest = null;
  }

  /* ==================== 迷你趋势线 ==================== */

  function renderSparkline(inst) {
    if (!fit(inst)) return;
    var opts = inst.opts || {};
    var ctx = inst.ctx;
    var W = inst.w;
    var H = inst.h;
    var t = theme();
    var data = (Array.isArray(opts.data) ? opts.data : []).map(numOrNull);
    var values = data.filter(function (value) { return value !== null; });
    if (!values.length) {
      setFont(ctx, 11);
      ctx.fillStyle = t.empty;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText('暂无数据', W / 2, H / 2);
      inst.hits = [];
      inst.hitTest = null;
      return;
    }
    var min = Math.min.apply(null, values);
    var max = Math.max.apply(null, values);
    if (min === max) { min -= 1; max += 1; }
    var color = opts.color || t.colors[0];
    var padX = 2;
    var padY = 4;
    var plotWidth = Math.max(1, W - padX * 2);
    var plotHeight = Math.max(1, H - padY * 2);
    var count = data.length;
    function xAt(index) { return count <= 1 ? W / 2 : padX + (plotWidth * index) / (count - 1); }
    function yAt(value) { return padY + plotHeight - ((value - min) / (max - min)) * plotHeight; }
    var points = data.map(function (value, index) {
      return value === null ? null : { x: xAt(index), y: yAt(value), value: value };
    });
    var segments = [];
    var current = null;
    points.forEach(function (point) {
      if (point) {
        if (!current) { current = []; segments.push(current); }
        current.push(point);
      } else {
        current = null;
      }
    });
    if (opts.fill !== false) {
      segments.forEach(function (segment) {
        if (segment.length < 2) return;
        ctx.beginPath();
        ctx.moveTo(segment[0].x, H - padY);
        segment.forEach(function (point) { ctx.lineTo(point.x, point.y); });
        ctx.lineTo(segment[segment.length - 1].x, H - padY);
        ctx.closePath();
        var gradient = ctx.createLinearGradient(0, 0, 0, H);
        gradient.addColorStop(0, colorWithAlpha(color, 0.32));
        gradient.addColorStop(1, colorWithAlpha(color, 0.02));
        ctx.fillStyle = gradient;
        ctx.fill();
      });
    }
    ctx.save();
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.6;
    ctx.lineJoin = 'round';
    segments.forEach(function (segment) {
      if (segment.length === 1) {
        ctx.fillStyle = color;
        ctx.beginPath();
        ctx.arc(segment[0].x, segment[0].y, 1.8, 0, Math.PI * 2);
        ctx.fill();
        return;
      }
      ctx.beginPath();
      segment.forEach(function (point, index) {
        if (index === 0) ctx.moveTo(point.x, point.y);
        else ctx.lineTo(point.x, point.y);
      });
      ctx.stroke();
    });
    var last = points[points.length - 1];
    if (last) {
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.arc(last.x, last.y, 2.4, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();
    inst.hits = [];
    inst.hitTest = function (mouseX) {
      if (mouseX < 0 || mouseX > W) return null;
      var index = count <= 1 ? 0 : Math.round((mouseX - padX) / (plotWidth / (count - 1)));
      index = clamp(index, 0, count - 1);
      if (data[index] === null) return null;
      var title = opts.labels && opts.labels[index] !== undefined && opts.labels[index] !== null
        ? String(opts.labels[index])
        : '第 ' + (index + 1) + ' 点';
      return {
        key: index,
        html: tooltipHtml(title, [{
          name: '数值',
          color: color,
          value: compactNumber(data[index])
        }])
      };
    };
  }

  /* ==================== 代理生命周期大盘 ==================== */

  function prefersReducedMotion() {
    try {
      return !!(global.matchMedia && global.matchMedia('(prefers-reduced-motion: reduce)').matches);
    } catch (err) {
      return false;
    }
  }

  function lifeNumber(value) {
    var number = numOrNull(value);
    return number === null ? 0 : Math.max(0, number);
  }

  function lifeFormat(value) {
    var number = lifeNumber(value);
    return number >= 10000 ? compactNumber(number) : String(number);
  }

  /* tooltip 中使用完整千分位数字，避免大数被紧凑格式隐藏细节 */
  function lifeFull(value) {
    var number = lifeNumber(value);
    try { return number.toLocaleString('zh-CN'); } catch (err) { return String(number); }
  }

  function lifeTargetFromOpts(opts) {
    var sources = Array.isArray(opts.sources) ? opts.sources : [];
    var sourceMap = {};
    sources.forEach(function (item, index) {
      if (!item) return;
      var key = String(item.name === null || item.name === undefined ? '#' + index : item.name);
      sourceMap[key] = {
        alive: lifeNumber(item.alive),
        fetchAll: lifeNumber(item.fetchAll)
      };
    });
    return {
      values: {
        fetchedTotal: lifeNumber(opts.fetchedTotal),
        poolTotal: lifeNumber(opts.poolTotal),
        validTotal: lifeNumber(opts.validTotal),
        invalidTotal: lifeNumber(opts.invalidTotal),
        removed: lifeNumber(opts.removed),
        fetched: lifeNumber(opts.fetched),
        saved: lifeNumber(opts.saved),
        checked: lifeNumber(opts.checked),
        alive: lifeNumber(opts.alive)
      },
      sources: sourceMap
    };
  }

  /* 数字平滑过渡：数据变更时从当前显示值 count-up 到目标值 */
  function lifeSnapshot(inst, target) {
    var now = Date.now();
    var signature = JSON.stringify(target);
    if (inst._lifeSig !== signature) {
      inst._lifeSig = signature;
      inst._lifeTarget = target;
      inst._lifeFrom = inst._lifeShown || { values: {}, sources: {} };
      inst._lifeStart = now;
    }
    var to = inst._lifeTarget || target;
    var reduce = prefersReducedMotion();
    var raw = reduce ? 1 : clamp((now - (inst._lifeStart || now)) / 650, 0, 1);
    var eased = 1 - Math.pow(1 - raw, 3);
    var from = inst._lifeFrom || { values: {}, sources: {} };
    var shown = { values: {}, sources: {} };
    Object.keys(to.values).forEach(function (key) {
      var start = lifeNumber(from.values ? from.values[key] : 0);
      var end = to.values[key];
      shown.values[key] = Math.round(start + (end - start) * eased);
    });
    Object.keys(to.sources).forEach(function (key) {
      var start = (from.sources && from.sources[key]) || {};
      var end = to.sources[key];
      var startValues = {};
      Object.keys(end).forEach(function (field) {
        var startValue = lifeNumber(start[field]);
        startValues[field] = Math.round(startValue + (end[field] - startValue) * eased);
      });
      shown.sources[key] = startValues;
    });
    inst._lifeShown = shown;
    return { values: shown.values, sources: shown.sources, reduce: reduce, time: now / 1000 };
  }

  function lifeQuadPoint(from, control, to, t) {
    var mt = 1 - t;
    return {
      x: mt * mt * from.x + 2 * mt * t * control.x + t * t * to.x,
      y: mt * mt * from.y + 2 * mt * t * control.y + t * t * to.y
    };
  }

  function lifeArrowHead(ctx, x, y, angle, color, size) {
    ctx.save();
    ctx.translate(x, y);
    ctx.rotate(angle);
    ctx.fillStyle = color;
    ctx.beginPath();
    ctx.moveTo(0, 0);
    ctx.lineTo(-size, -size * 0.55);
    ctx.lineTo(-size, size * 0.55);
    ctx.closePath();
    ctx.fill();
    ctx.restore();
  }

  function lifeFlow(ctx, options) {
    var from = options.from;
    var to = options.to;
    var control = options.control || { x: (from.x + to.x) / 2, y: (from.y + to.y) / 2 };
    var color = options.color || '#3ddc97';
    var time = options.time || 0;
    var reduce = !!options.reduce;
    var active = !!options.active;
    ctx.save();
    ctx.strokeStyle = colorWithAlpha(color, active ? 0.62 : 0.24);
    ctx.lineWidth = active ? 2 : 1.3;
    ctx.beginPath();
    ctx.moveTo(from.x, from.y);
    ctx.quadraticCurveTo(control.x, control.y, to.x, to.y);
    ctx.stroke();
    var before = lifeQuadPoint(from, control, to, 0.93);
    var tip = lifeQuadPoint(from, control, to, 1);
    var angle = Math.atan2(tip.y - before.y, tip.x - before.x);
    lifeArrowHead(ctx, tip.x, tip.y, angle, colorWithAlpha(color, active ? 0.95 : 0.6), active ? 7 : 5.5);
    if (!reduce) {
      var particleCount = clamp(Math.floor(options.particles || 2), 1, 6);
      for (var i = 0; i < particleCount; i += 1) {
        var t = ((time * (options.speed || 0.22) + (options.phase || 0) + i / particleCount) % 1);
        if (t < 0.03 || t > 0.96) continue;
        var point = lifeQuadPoint(from, control, to, t);
        ctx.fillStyle = colorWithAlpha(color, 0.85);
        ctx.beginPath();
        ctx.arc(point.x, point.y, particleCount > 3 ? 1.6 : 2, 0, Math.PI * 2);
        ctx.fill();
      }
    }
    ctx.restore();
  }

  function renderLifecycle(inst) {
    if (!fit(inst)) return;
    var opts = inst.opts || {};
    var ctx = inst.ctx;
    var t = theme();
    var W = inst.w;
    var H = inst.h;
    var sources = Array.isArray(opts.sources) ? opts.sources : [];
    var hasCounts = !!(lifeNumber(opts.fetchedTotal) || lifeNumber(opts.poolTotal) ||
      lifeNumber(opts.invalidTotal) || lifeNumber(opts.removed) || lifeNumber(opts.fetched));
    if (opts.empty || (!sources.length && !hasCounts)) {
      inst.hits = [];
      inst.hitTest = null;
      inst.hoverKey = null;
      drawEmpty(inst, '暂无生命周期数据（等待抓取/检测运行）');
      return;
    }
    var state = lifeSnapshot(inst, lifeTargetFromOpts(opts));
    var v = state.values;
    var reduce = state.reduce;
    var time = state.time;
    var hoverKey = typeof inst.hoverKey === 'string' ? inst.hoverKey : null;
    var compact = W < 640;
    var padX = 12;
    var legendItems = [
      { name: '顶部 = 各源抓取全部代理', color: '#3ddc97' },
      { name: '中心 = 所有抓取代理', color: '#22d3ee' },
      { name: '绿色 = 各源有效代理', color: '#3ddc97' },
      { name: '灰色 = 无效 / 失效', color: '#94a3b8' },
      { name: '箭头 = 流转 / 清除', color: '#ffb547' }
    ];
    var legend = measureLegend(ctx, legendItems, W - padX * 2);
    var legendH = legend ? legend.height : 0;
    var legendTop = H - legendH - 6;

    /* ---------- 顶部：启用源小卡片（显示全部抓取数 + 有效数，最多两行） ---------- */
    var cardH = 44;
    var cardGap = 8;
    var cardW = clamp(Math.floor((W - padX * 2 - cardGap * 3) / 4), 88, 126);
    var columns = Math.max(1, Math.floor((W - padX * 2 + cardGap) / (cardW + cardGap)));
    var maxSlots = columns * 2;
    var overflow = Math.max(0, sources.length - maxSlots);
    var visibleCount = Math.min(sources.length, maxSlots - (overflow > 0 ? 1 : 0));
    var displaySources = sources.slice(0, visibleCount);
    var gridCount = displaySources.length + (overflow > 0 ? 1 : 0);
    var rows = Math.max(1, Math.ceil(gridCount / columns));
    var gridWidth = columns * cardW + (columns - 1) * cardGap;
    var gridLeft = Math.max(padX, (W - gridWidth) / 2);
    var cardsTop = 8;
    var cardsBottom = cardsTop + rows * cardH + (rows - 1) * cardGap;
    var maxFetchAll = 1;
    displaySources.forEach(function (item) {
      var key = String(item.name === null || item.name === undefined ? '' : item.name);
      var shown = state.sources[key] || {};
      maxFetchAll = Math.max(maxFetchAll, lifeNumber(shown.fetchAll), lifeNumber(item.fetchAll));
    });
    var cardRects = [];
    var sourceFlows = [];
    displaySources.forEach(function (item, index) {
      var key = String(item.name === null || item.name === undefined ? '#' + index : item.name);
      var label = String(item.label || item.name || key);
      var shown = state.sources[key] || { alive: 0, fetchAll: 0 };
      var column = index % columns;
      var row = Math.floor(index / columns);
      var x = gridLeft + column * (cardW + cardGap);
      var y = cardsTop + row * (cardH + cardGap);
      var keyName = 'src:' + key;
      var active = hoverKey === keyName;
      ctx.save();
      roundRect(ctx, x, y, cardW, cardH, 7);
      ctx.fillStyle = active ? colorWithAlpha('#3ddc97', 0.16) : colorWithAlpha(t.textStrong, 0.05);
      ctx.fill();
      ctx.strokeStyle = active ? colorWithAlpha('#3ddc97', 0.9) : colorWithAlpha(t.text, 0.16);
      ctx.lineWidth = active ? 1.6 : 1;
      ctx.stroke();
      setFont(ctx, 11, '600');
      ctx.fillStyle = t.textStrong;
      ctx.textAlign = 'left';
      ctx.textBaseline = 'middle';
      ctx.fillText(truncateText(ctx, label, cardW - 16), x + 8, y + 11);
      setFont(ctx, 10);
      ctx.fillStyle = '#9ff0c8';
      ctx.fillText('抓取 ' + lifeFormat(shown.fetchAll), x + 8, y + 25);
      ctx.fillStyle = '#3ddc97';
      ctx.textAlign = 'right';
      ctx.fillText('有效 ' + lifeFormat(shown.alive), x + cardW - 8, y + 25);
      var ratio = clamp((lifeNumber(item.fetchAll) || 0) / maxFetchAll, 0, 1);
      roundRect(ctx, x + 8, y + cardH - 8, cardW - 16, 3, 1.5);
      ctx.fillStyle = colorWithAlpha('#3ddc97', 0.18);
      ctx.fill();
      if (ratio > 0.02) {
        roundRect(ctx, x + 8, y + cardH - 8, Math.max(2, (cardW - 16) * ratio), 3, 1.5);
        ctx.fillStyle = colorWithAlpha('#3ddc97', 0.9);
        ctx.fill();
      }
      ctx.restore();
      cardRects.push({
        key: keyName,
        x: x,
        y: y,
        w: cardW,
        h: cardH,
        html: tooltipHtml(label, [
          { name: '全部抓取', color: '#3ddc97', value: lifeFull(shown.fetchAll) },
          { name: '当前有效', color: '#22d3ee', value: lifeFull(shown.alive) },
          { name: '检测状态', color: '#ffb547', value: String(item.statusText || '--') }
        ])
      });
      sourceFlows.push({ from: { x: x + cardW / 2, y: y + cardH }, key: keyName, fetchAll: lifeNumber(shown.fetchAll) });
    });
    if (overflow > 0) {
      var overflowIndex = displaySources.length;
      var ox = gridLeft + (overflowIndex % columns) * (cardW + cardGap);
      var oy = cardsTop + Math.floor(overflowIndex / columns) * (cardH + cardGap);
      ctx.save();
      roundRect(ctx, ox, oy, cardW, cardH, 7);
      ctx.fillStyle = colorWithAlpha(t.textStrong, 0.04);
      ctx.fill();
      ctx.strokeStyle = colorWithAlpha(t.text, 0.12);
      ctx.lineWidth = 1;
      ctx.stroke();
      setFont(ctx, 11, '600');
      ctx.fillStyle = t.text;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText('+' + overflow + ' 个源', ox + cardW / 2, oy + cardH / 2 - 5);
      setFont(ctx, 9.5);
      ctx.fillStyle = t.empty;
      ctx.fillText('其余源已省略', ox + cardW / 2, oy + cardH / 2 + 10);
      ctx.restore();
    }

    /* ---------- 中央「所有抓取代理池」布局 ---------- */
    var centerTop = cardsBottom + 16;
    var centerBottom = legendTop - 6;
    var areaH = Math.max(170, centerBottom - centerTop);
    var poolCx = compact ? W / 2 : Math.max(padX + 150, W * 0.38);
    var poolRy = Math.max(46, Math.min(compact ? 50 : 66, areaH * 0.20));
    var poolRx = Math.max(56, Math.min(compact ? W * 0.24 : W * 0.115, 100));
    var ringRx = compact ? 0 : poolRx + 92;
    var ringRy = compact ? 0 : poolRy + 54;
    var poolCy;
    if (compact) {
      poolCy = centerTop + Math.min(areaH * 0.30, 96);
    } else {
      poolCy = centerTop + Math.min(areaH * 0.40, legendTop - centerTop - ringRy - 42);
    }
    if (poolCy - poolRy < centerTop + 26) poolCy = centerTop + poolRy + 26;

    /* 绿色小池数据：按有效数排序，取前 N 个，剩余聚合为「其他」 */
    var greenSourceList = sources.map(function (item) {
      var key = String(item.name === null || item.name === undefined ? '' : item.name);
      var shown = state.sources[key] || {};
      return {
        key: 'green:' + key,
        name: key,
        label: String(item.label || item.name || key),
        alive: lifeNumber(shown.alive)
      };
    }).filter(function (item) { return item.alive > 0; });
    greenSourceList.sort(function (a, b) { return b.alive - a.alive; });
    var maxGreen = compact ? 6 : 9;
    var greenItems = greenSourceList.slice(0, greenSourceList.length > maxGreen ? maxGreen - 1 : maxGreen);
    if (greenSourceList.length > greenItems.length) {
      var rest = greenSourceList.slice(greenItems.length);
      var restAlive = 0;
      rest.forEach(function (item) { restAlive += item.alive; });
      greenItems.push({ key: 'green:__other', name: '__other', label: '其他源', alive: restAlive });
    }
    var greenPillW = compact ? 62 : 68;
    var greenPillH = compact ? 26 : 28;
    var greenRects = [];
    if (greenItems.length) {
      if (compact) {
        var perRow = Math.max(2, Math.floor((W - padX * 2 + 8) / (greenPillW + 8)));
        greenItems.forEach(function (item, index) {
          var row = Math.floor(index / perRow);
          var col = index % perRow;
          var rowCount = Math.min(perRow, greenItems.length - row * perRow);
          var rowWidth = rowCount * greenPillW + (rowCount - 1) * 8;
          var x = (W - rowWidth) / 2 + col * (greenPillW + 8);
          var y = poolCy + poolRy + 20 + row * (greenPillH + 8);
          greenRects.push({ item: item, x: x, y: y, w: greenPillW, h: greenPillH, cx: x + greenPillW / 2, cy: y + greenPillH / 2 });
        });
      } else {
        var startAngle = Math.PI * 0.96;
        var endAngle = Math.PI * 0.04;
        var span = startAngle - endAngle;
        greenItems.forEach(function (item, index) {
          var angle = greenItems.length <= 1 ? Math.PI / 2 : startAngle - span * (index / (greenItems.length - 1));
          var cx = poolCx + ringRx * Math.cos(angle);
          var cy = poolCy + ringRy * Math.sin(angle);
          greenRects.push({
            item: item,
            x: cx - greenPillW / 2,
            y: cy - greenPillH / 2,
            w: greenPillW,
            h: greenPillH,
            cx: cx,
            cy: cy
          });
        });
      }
    }
    var greenBottom = poolCy + poolRy;
    greenRects.forEach(function (item) { greenBottom = Math.max(greenBottom, item.y + item.h); });

    /* ---------- 灰色无效/失效池 与 清除出口 ---------- */
    var invalidW = compact ? Math.min(190, W - 2 * padX) : 128;
    var invalidH = compact ? 48 : 64;
    var invalidX;
    var invalidY;
    if (compact) {
      invalidX = (W - invalidW) / 2;
      invalidY = greenBottom + 18;
    } else {
      invalidX = W - padX - invalidW;
      invalidY = poolCy - invalidH / 2;
    }
    if (invalidY < cardsBottom + 10) invalidY = cardsBottom + 10;
    var clearR = compact ? 18 : 21;
    var clearX = invalidX + invalidW / 2;
    var clearY = invalidY + invalidH + (compact ? 30 : 34);
    if (clearY + clearR > legendTop - 2) {
      clearY = legendTop - clearR - 2;
      if (invalidY + invalidH > clearY - clearR - 8) invalidY = Math.max(cardsBottom + 10, clearY - clearR - 8 - invalidH);
    }

    var poolHover = hoverKey === 'pool';
    var invalidHover = hoverKey === 'invalid';
    var clearHover = hoverKey === 'clear';

    /* ---------- 源抓取 → 中央池（绿色，粒子密度随抓取量增加） ---------- */
    sourceFlows.forEach(function (flow, index) {
      var frac = sourceFlows.length <= 1 ? 0.5 : index / (sourceFlows.length - 1);
      var endX = poolCx + (frac - 0.5) * poolRx * 1.3;
      var offX = clamp((endX - poolCx) / poolRx, -1, 1);
      var end = {
        x: endX,
        y: poolCy - poolRy * Math.sqrt(Math.max(0, 1 - offX * offX)) + 4
      };
      lifeFlow(ctx, {
        from: flow.from,
        to: end,
        control: { x: (flow.from.x + end.x) / 2, y: flow.from.y + (end.y - flow.from.y) * 0.45 },
        color: '#3ddc97',
        time: time,
        phase: index * 0.11,
        reduce: reduce,
        active: hoverKey === flow.key,
        speed: 0.22,
        particles: 2 + Math.min(3, Math.floor(flow.fetchAll / 500))
      });
    });

    /* ---------- 中央「所有抓取代理池」（呼吸） ---------- */
    var pulse = reduce ? 0 : (Math.sin(time * 1.7) * 0.5 + 0.5);
    ctx.save();
    var glow = ctx.createRadialGradient(poolCx, poolCy, 4, poolCx, poolCy, poolRx * (1.25 + pulse * 0.18));
    glow.addColorStop(0, colorWithAlpha('#22d3ee', 0.30 + pulse * 0.12));
    glow.addColorStop(0.62, colorWithAlpha('#4f8cff', 0.14));
    glow.addColorStop(1, colorWithAlpha('#4f8cff', 0));
    ctx.fillStyle = glow;
    ctx.beginPath();
    ctx.ellipse(poolCx, poolCy, poolRx * (1.25 + pulse * 0.18), poolRy * (1.22 + pulse * 0.14), 0, 0, Math.PI * 2);
    ctx.fill();
    ctx.beginPath();
    ctx.ellipse(poolCx, poolCy, poolRx, poolRy, 0, 0, Math.PI * 2);
    var poolFill = ctx.createRadialGradient(poolCx, poolCy - poolRy * 0.2, 6, poolCx, poolCy, poolRx);
    poolFill.addColorStop(0, colorWithAlpha('#22d3ee', 0.34));
    poolFill.addColorStop(1, colorWithAlpha('#4f8cff', 0.10));
    ctx.fillStyle = poolFill;
    ctx.fill();
    ctx.strokeStyle = colorWithAlpha('#22d3ee', poolHover ? 1 : 0.72);
    ctx.lineWidth = poolHover ? 2.4 : 1.6 + pulse * 0.4;
    ctx.stroke();
    ctx.restore();
    ctx.save();
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    setFont(ctx, 10.5);
    ctx.fillStyle = colorWithAlpha(t.textStrong, 0.72);
    ctx.fillText('所有抓取代理', poolCx, poolCy - poolRy * 0.46);
    setFont(ctx, Math.round(clamp(poolRx * 0.38, 18, 30)), '700');
    ctx.fillStyle = t.textStrong;
    ctx.fillText(lifeFormat(v.fetchedTotal), poolCx, poolCy - poolRy * 0.04);
    setFont(ctx, 10);
    ctx.fillStyle = '#9ff0c8';
    ctx.fillText('当前存活 ' + lifeFormat(v.poolTotal), poolCx, poolCy + poolRy * 0.40);
    setFont(ctx, 9.5);
    ctx.fillStyle = t.empty;
    ctx.fillText('类型 ' + Object.keys(opts.types || {}).length + ' 种', poolCx, poolCy + poolRy * 0.70);
    ctx.restore();

    /* ---------- 最近一轮抓取统计（中央池上方，若空间允许） ---------- */
    var batchY = poolCy - poolRy - 30;
    if (batchY > centerTop + 6) {
      ctx.save();
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      setFont(ctx, 10);
      ctx.fillStyle = colorWithAlpha(t.textStrong, 0.6);
      ctx.fillText('最近一轮抓取 ' + lifeFormat(v.fetched) + ' · 格式有效 ' + lifeFormat(v.saved), poolCx, batchY);
      ctx.restore();
    }

    /* ---------- 中央池 → 各源绿色有效池（绿色粒子） ---------- */
    greenRects.forEach(function (rect, index) {
      var active = hoverKey === rect.item.key;
      /* 小型绿色池 */
      ctx.save();
      roundRect(ctx, rect.x, rect.y, rect.w, rect.h, rect.h / 2);
      ctx.fillStyle = active ? colorWithAlpha('#3ddc97', 0.28) : colorWithAlpha('#3ddc97', 0.14);
      ctx.fill();
      ctx.strokeStyle = colorWithAlpha('#3ddc97', active ? 0.95 : 0.55);
      ctx.lineWidth = active ? 1.6 : 1;
      ctx.stroke();
      setFont(ctx, 9.5, '600');
      ctx.fillStyle = t.textStrong;
      ctx.textAlign = 'left';
      ctx.textBaseline = 'middle';
      ctx.fillText(truncateText(ctx, rect.item.label, rect.w - 34), rect.x + 8, rect.cy);
      setFont(ctx, 10.5, '700');
      ctx.fillStyle = '#9ff0c8';
      ctx.textAlign = 'right';
      ctx.fillText(lifeFormat(rect.item.alive), rect.x + rect.w - 8, rect.cy);
      ctx.restore();
      /* 中央池 → 绿色池 连线/粒子 */
      var dx = rect.cx - poolCx;
      var dy = rect.cy - poolCy;
      var dist = Math.sqrt(dx * dx + dy * dy) || 1;
      var start = {
        x: poolCx + (dx / dist) * poolRx * 0.92,
        y: poolCy + (dy / dist) * poolRy * 0.92
      };
      lifeFlow(ctx, {
        from: start,
        to: { x: rect.cx, y: rect.cy },
        control: { x: (start.x + rect.cx) / 2 + dx * 0.08, y: (start.y + rect.cy) / 2 + dy * 0.08 },
        color: '#3ddc97',
        time: time,
        phase: index * 0.19,
        reduce: reduce,
        active: active,
        speed: 0.3,
        particles: 2
      });
    });

    /* ---------- 中央池 → 灰色无效池（橙红粒子） ---------- */
    var invalidFrom;
    var invalidTo;
    var checkControl;
    if (compact) {
      invalidFrom = { x: poolCx, y: poolCy + poolRy * 0.95 };
      invalidTo = { x: invalidX + invalidW / 2, y: invalidY };
      checkControl = { x: poolCx, y: (invalidFrom.y + invalidTo.y) / 2 };
    } else {
      invalidFrom = { x: poolCx + poolRx * 0.96, y: poolCy + 6 };
      invalidTo = { x: invalidX, y: invalidY + invalidH / 2 };
      checkControl = { x: (invalidFrom.x + invalidTo.x) / 2, y: invalidFrom.y - 22 };
    }
    lifeFlow(ctx, {
      from: invalidFrom,
      to: invalidTo,
      control: checkControl,
      color: '#ff8a5b',
      time: time,
      phase: 0.2,
      reduce: reduce,
      active: invalidHover,
      particles: 2
    });

    /* ---------- 灰色无效/失效池 ---------- */
    ctx.save();
    roundRect(ctx, invalidX, invalidY, invalidW, invalidH, 10);
    ctx.fillStyle = colorWithAlpha('#94a3b8', invalidHover ? 0.22 : 0.11);
    ctx.fill();
    ctx.strokeStyle = colorWithAlpha('#94a3b8', invalidHover ? 0.9 : 0.48);
    ctx.lineWidth = invalidHover ? 1.8 : 1.2;
    ctx.stroke();
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    setFont(ctx, 10);
    ctx.fillStyle = colorWithAlpha(t.textStrong, 0.7);
    ctx.fillText('无效 / 失效代理', invalidX + invalidW / 2, invalidY + invalidH * 0.27);
    setFont(ctx, 19, '700');
    ctx.fillStyle = '#cbd5e1';
    ctx.fillText(lifeFormat(v.invalidTotal), invalidX + invalidW / 2, invalidY + invalidH * 0.55);
    setFont(ctx, 9);
    ctx.fillStyle = t.empty;
    ctx.fillText('本轮检测移除 ' + lifeFormat(v.removed), invalidX + invalidW / 2, invalidY + invalidH * 0.80);
    ctx.restore();

    /* ---------- 无效池 → 清除出口（灰色粒子） ---------- */
    lifeFlow(ctx, {
      from: { x: clearX, y: invalidY + invalidH },
      to: { x: clearX, y: clearY - clearR },
      control: { x: clearX, y: (invalidY + invalidH + clearY - clearR) / 2 },
      color: '#94a3b8',
      time: time,
      phase: 0.55,
      reduce: reduce,
      active: clearHover,
      speed: 0.26,
      particles: 2
    });
    ctx.save();
    ctx.beginPath();
    ctx.arc(clearX, clearY, clearR, 0, Math.PI * 2);
    ctx.fillStyle = colorWithAlpha('#94a3b8', clearHover ? 0.24 : 0.11);
    ctx.fill();
    ctx.strokeStyle = colorWithAlpha('#94a3b8', clearHover ? 0.9 : 0.52);
    ctx.lineWidth = clearHover ? 1.8 : 1.2;
    ctx.stroke();
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    setFont(ctx, 10.5, '600');
    ctx.fillStyle = '#cbd5e1';
    ctx.fillText('清除', clearX, clearY - 2);
    setFont(ctx, 8.5);
    ctx.fillStyle = t.empty;
    ctx.fillText('出口', clearX, clearY + 10);
    ctx.restore();

    /* ---------- 图例 ---------- */
    if (legend && legend.items.length) drawLegend(ctx, legend, padX, legendTop);

    /* ---------- 悬停命中区与 tooltip ---------- */
    var types = opts.types || {};
    var typeParts = Object.keys(types).slice(0, 4).map(function (key) {
      return key + ' ' + lifeFormat(types[key]);
    });
    var hits = cardRects.slice();
    greenRects.forEach(function (rect) {
      hits.push({
        key: rect.item.key,
        type: 'rect',
        x: rect.x,
        y: rect.y,
        w: rect.w,
        h: rect.h,
        html: tooltipHtml(rect.item.label, [
          { name: '有效代理', color: '#3ddc97', value: lifeFull(rect.item.alive) },
          { name: '说明', color: '#22d3ee', value: '筛选后进入存活池的该源代理' }
        ])
      });
    });
    hits.push({
      key: 'pool',
      type: 'ellipse',
      cx: poolCx,
      cy: poolCy,
      rx: poolRx,
      ry: poolRy,
      html: tooltipHtml('所有抓取代理池', [
        { name: '累计抓取总数', color: '#22d3ee', value: lifeFull(v.fetchedTotal) },
        { name: '当前池内存活', color: '#3ddc97', value: lifeFull(v.poolTotal) },
        { name: '代理类型分布', color: '#4f8cff', value: typeParts.length ? typeParts.join(' · ') : '--' },
        { name: '最近抓取', color: '#94a3b8', value: opts.fetchAt ? String(opts.fetchAt) : '--' }
      ])
    });
    hits.push({
      key: 'invalid',
      type: 'rect',
      x: invalidX,
      y: invalidY,
      w: invalidW,
      h: invalidH,
      html: tooltipHtml('无效 / 失效代理', [
        { name: '无效 / 失效总数', color: '#94a3b8', value: lifeFull(v.invalidTotal) },
        { name: '本轮检测移除', color: '#ffb547', value: lifeFull(v.removed) },
        { name: '计算方式', color: '#22d3ee', value: '所有抓取 − 各源有效之和' },
        { name: '最近检测', color: '#94a3b8', value: opts.checkAt ? String(opts.checkAt) : '--' }
      ])
    });
    hits.push({
      key: 'clear',
      type: 'ellipse',
      cx: clearX,
      cy: clearY,
      rx: clearR + 4,
      ry: clearR + 4,
      html: tooltipHtml('清除出口', [
        { name: '已清除失效代理', color: '#94a3b8', value: lifeFull(v.removed) },
        { name: '说明', color: '#ffb547', value: '失效代理被清除出池' }
      ])
    });
    inst.hits = [];
    inst.hitTest = function (x, y) {
      for (var i = hits.length - 1; i >= 0; i -= 1) {
        var hit = hits[i];
        if (hit.type === 'ellipse') {
          var dx = (x - hit.cx) / hit.rx;
          var dy = (y - hit.cy) / hit.ry;
          if (dx * dx + dy * dy <= 1) return hit;
        } else if (x >= hit.x && x <= hit.x + hit.w && y >= hit.y && y <= hit.y + hit.h) {
          return hit;
        }
      }
      return null;
    };

    /* ---------- 持续动画（粒子 + 呼吸）；prefers-reduced-motion 时停止 ---------- */
    if (!reduce) scheduleLifecycleFrame(inst);
  }

  /* 生命周期持续动画是否继续：销毁、页面关闭、元素移除或标签页隐藏时停止 */
  function lifecycleAlive(inst) {
    if (!inst || inst.destroyed) return false;
    try { if (global.closed) return false; } catch (err) { /* ignore */ }
    if (inst.el && inst.el.isConnected === false) return false;
    try {
      if (global.document && global.document.visibilityState === 'hidden') return false;
    } catch (err) { /* ignore */ }
    return true;
  }

  function scheduleLifecycleFrame(inst) {
    if (!lifecycleAlive(inst) || inst._lifeRaf) return;
    inst._lifeRaf = global.requestAnimationFrame(function (timestamp) {
      inst._lifeRaf = 0;
      if (!lifecycleAlive(inst)) return;
      var now = typeof timestamp === 'number' ? timestamp : Date.now();
      /* 限帧约 25fps，避免长时间仪表盘动画占用过多 CPU */
      if (inst._lifeLastFrame && now - inst._lifeLastFrame < 38) {
        scheduleLifecycleFrame(inst);
        return;
      }
      inst._lifeLastFrame = now;
      inst.render();
    });
  }

  function lifecycleChart(el, opts) {
    var existing = el ? instancesByEl.get(el) : null;
    if (existing && existing.kind === 'lifecycle') {
      existing.opts = opts || {};
      existing.render();
      return existing;
    }
    var inst = createChart(el, opts, renderLifecycle);
    if (inst) inst.kind = 'lifecycle';
    return inst;
  }


  /* ==================== 对外 API ==================== */

  var PPCharts = {
    version: '1.1.0',
    palette: PALETTE.slice(),
    line: function (el, opts) { return createChart(el, opts, renderLine); },
    bar: function (el, opts) { return createChart(el, opts, renderBar); },
    stackedBar: function (el, opts) { return createChart(el, opts, renderStackedBar); },
    donut: function (el, opts) { return createChart(el, opts, renderDonut); },
    gauge: function (el, opts) { return createChart(el, opts, renderGauge); },
    sparkline: function (el, opts) { return createChart(el, opts, renderSparkline); },
    lifecycle: lifecycleChart,
    destroy: function (el) { destroyChart(el); },
    destroyAll: function () {
      Array.from(instances).forEach(function (inst) { inst.destroy(); });
    },
    resizeAll: function () {
      instances.forEach(function (inst) { inst.render(); });
    }
  };

  global.PPCharts = PPCharts;
  if (typeof module !== 'undefined' && module.exports) module.exports = PPCharts;

}(typeof window !== 'undefined' ? window : this));
