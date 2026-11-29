/* ================================================================
   搜索：关键词 + 时间范围 → 树形结果
   ----------------------------------------------------------------
   数据全部从页面自身提取（待办行 + 右栏折叠区），不发任何请求，
   保住「单文件版离线可用」这条铁律。

   时间范围选择器仿 Notion / Linear 那套：左边快捷范围，右边月历，
   点两下选起止，起止同一天就是单日。
   ================================================================ */
(function () {
  var bar = document.getElementById("sbar");
  if (!bar) return;

  var input = document.getElementById("sbar-input");
  var dateBtn = document.getElementById("sbar-date");
  var dateTxt = document.getElementById("sbar-date-txt");
  var panel = document.getElementById("sbar-panel");
  var quickBox = document.getElementById("sbar-quick");
  var calBox = document.getElementById("sbar-cal");
  var tree = document.getElementById("sbar-tree");

  /* ---------------- 1. 建索引 ---------------- */

  var DAY = 86400000;

  function parseAnyDate(text) {
    // 支持 11-17 / 11月17日 / 2026-11-17
    var m = String(text || "").match(/(\d{1,2})-(\d{1,2})(?!\d)/);
    if (m) return new Date(2026, parseInt(m[1], 10) - 1, parseInt(m[2], 10)).getTime();
    m = String(text || "").match(/(\d{1,2})月(\d{1,2})日/);
    if (m) return new Date(2026, parseInt(m[1], 10) - 1, parseInt(m[2], 10)).getTime();
    m = String(text || "").match(/(\d{4})-(\d{2})-(\d{2})/);
    if (m) return new Date(+m[1], +m[2] - 1, +m[3]).getTime();
    return null;
  }

  function norm(s) {
    return String(s || "").replace(/\s+/g, " ").trim();
  }

  function buildIndex() {
    var out = [];

    // ① 待办：左栏泳道。结构是「.lane-pack 里 h3 与 .row 平铺」，
    //    不是每组一个容器 —— 所以顺序扫子节点，遇到 h3 换组。
    function titleOf(row) {
    // 合并版里标题在 .t；老结构是 .row-name（里面还嵌着 badge，只取纯文本）
    var el = row.querySelector(".row-name") || row.querySelector(".t");
    if (!el) return "";
    var text = norm(Array.prototype.filter.call(el.childNodes, function (n) {
      return n.nodeType === 3;
    }).map(function (n) { return n.textContent; }).join(" "));
    return text || norm(el.textContent);
  }

  // ① 待办：每条泳道一个 .lane-pack，标题在 .lane-head，行在 .lane-body 里
  Array.prototype.forEach.call(document.querySelectorAll(".lane-pack"), function (pack) {
    var head = pack.querySelector(".lane-head");
    var lane = norm(head ? head.textContent : "").replace(/[（(].*?[)）]/g, "").trim() || "待办";
    var rows = pack.querySelectorAll(".row");
    Array.prototype.forEach.call(rows, function (row) {
      if (row.classList.contains("is-done") || row.classList.contains("is-dropped")) return;
      var title = titleOf(row);
      if (!title) return;
      var sub = norm((row.querySelector(".row-sub") || {}).textContent);
      var meta = norm((row.querySelector(".row-meta") || {}).textContent);
      out.push({
        kind: "action",
        lane: lane,
        title: title,
        text: [meta, sub].filter(Boolean).join(" · "),
        time: parseAnyDate(meta + " " + sub),
        el: row
      });
    });
  });

  // ①' 首屏那张「今天」卡：它不在泳道里，但一定是用户最想搜到的那条
  Array.prototype.forEach.call(document.querySelectorAll(".today-card"), function (card) {
    var h = card.querySelector("h2");
    var title = norm(h ? h.textContent : "");
    if (!title) return;
    var meta = norm((card.querySelector(".row-meta") || {}).textContent);
    var sub = norm((card.querySelector(".row-sub") || {}).textContent);
    out.push({
      kind: "action",
      lane: "今天",
      title: title,
      text: [meta, sub].filter(Boolean).join(" · "),
      time: parseAnyDate(meta + " " + sub),
      el: card
    });
  });

  // ② 依据：右栏折叠区
    var folds = document.querySelectorAll(".col-side .lsec--fold");
    Array.prototype.forEach.call(folds, function (sec) {
      var head = sec.querySelector(".fold-h");
      var body = sec.querySelector(".fold-b");
      var title = norm(head ? head.textContent : "依据");
      if (!title) return;
      // 折叠体里可能有多条（比如排程建议的每一段），拆成子项
      var subs = body ? body.querySelectorAll(".plan-item, .row, tr") : [];
      if (subs.length) {
        Array.prototype.forEach.call(subs, function (item) {
          var tx = norm(item.textContent);
          if (!tx) return;
          out.push({
            kind: "ref",
            lane: title,
            title: tx.slice(0, 46) + (tx.length > 46 ? "…" : ""),
            text: tx.length > 46 ? tx : "",
            time: parseAnyDate(tx),
            el: item
          });
        });
      } else {
        var whole = norm(body ? body.textContent : "");
        out.push({
          kind: "ref",
          lane: title,
          title: title,
          text: whole.slice(0, 80) + (whole.length > 80 ? "…" : ""),
          time: parseAnyDate(whole),
          el: sec
        });
      }
    });

    return out;
  }

  var INDEX = buildIndex();

  /* ---------------- 2. 时间范围 ---------------- */

  var range = { from: null, to: null };       // 时间戳，含两端
  var pickStart = null;                        // 已点下的起点（选到一半）
  var calMonth = (function () {
    var d = new Date();
    return new Date(d.getFullYear(), d.getMonth(), 1).getTime();
  })();

  function sameDay(a, b) {
    if (a === null || b === null) return false;
    var x = new Date(a), y = new Date(b);
    return x.getFullYear() === y.getFullYear() && x.getMonth() === y.getMonth() && x.getDate() === y.getDate();
  }

  function dayStart(ts) { var d = new Date(ts); d.setHours(0, 0, 0, 0); return d.getTime(); }
  function dayEnd(ts) { var d = new Date(ts); d.setHours(23, 59, 59, 999); return d.getTime(); }

  function fmt(ts) {
    var d = new Date(ts);
    return (d.getMonth() + 1) + "月" + d.getDate() + "日";
  }

  function setRange(from, to) {
    range.from = from === null ? null : dayStart(from);
    range.to = to === null ? null : dayEnd(to);
    if (range.from !== null && range.to !== null && range.to < range.from) {
      var tmp = range.from; range.from = dayStart(range.to); range.to = dayEnd(tmp);
    }
    if (range.from === null) {
      dateTxt.textContent = "时间范围";
      dateBtn.classList.remove("is-set");
    } else {
      dateTxt.textContent = sameDay(range.from, range.to)
        ? fmt(range.from)
        : fmt(range.from) + " – " + fmt(range.to);
      dateBtn.classList.add("is-set");
    }
    renderQuick();
    renderCal();
    renderTree();
  }

  var QUICKS = [
    ["最近 7 天", function () {
      var to = Date.now(), from = to - 6 * DAY;
      return [from, to];
    }],
    ["最近 30 天", function () {
      var to = Date.now(), from = to - 29 * DAY;
      return [from, to];
    }],
    ["本周", function () {
      var d = new Date();
      var dow = (d.getDay() + 6) % 7;           // 周一为首
      var mon = dayStart(d.getTime() - dow * DAY);
      return [mon, mon + 6 * DAY];
    }],
    ["本月", function () {
      var d = new Date();
      return [new Date(d.getFullYear(), d.getMonth(), 1).getTime(),
              new Date(d.getFullYear(), d.getMonth() + 1, 0).getTime()];
    }],
    ["清除", function () { return [null, null]; }]
  ];

  function renderQuick() {
    quickBox.innerHTML = "";
    QUICKS.forEach(function (q) {
      var b = document.createElement("button");
      b.type = "button";
      b.className = "sbar-q";
      b.textContent = q[0];
      b.addEventListener("click", function () {
        var r = q[1]();
        pickStart = null;
        setRange(r[0], r[1]);
        if (q[0] !== "清除") closePanel();
      });
      quickBox.appendChild(b);
    });
  }

  function renderCal() {
    var base = new Date(calMonth);
    var y = base.getFullYear(), mo = base.getMonth();
    var first = new Date(y, mo, 1);
    var startPad = (first.getDay() + 6) % 7;     // 周一为首
    var days = new Date(y, mo + 1, 0).getDate();

    var html = '<div class="sbar-cal-head">' +
      '<button type="button" class="sbar-nav" data-nav="-1">‹</button>' +
      '<span class="sbar-cal-title">' + y + ' 年 ' + (mo + 1) + ' 月</span>' +
      '<button type="button" class="sbar-nav" data-nav="1">›</button>' +
      '</div><div class="sbar-cal-grid">';

    ["一", "二", "三", "四", "五", "六", "日"].forEach(function (w) {
      html += '<span class="sbar-dow">' + w + '</span>';
    });
    for (var i = 0; i < startPad; i++) html += '<span class="sbar-cell is-empty"></span>';

    // 只按「已确定」的 range 渲染；选到一半的预览由 updatePreview 改 class 完成，
    // 不能在这里重建节点 —— 重建会把鼠标底下的格子换掉，预览会闪断。
    var pFrom = range.from === null ? null : dayStart(range.from);
    var pTo = range.from === null ? null : dayStart(range.to);

    var today = dayStart(Date.now());
    for (var d = 1; d <= days; d++) {
      var ts = new Date(y, mo, d).getTime();
      var cls = "sbar-cell";
      if (ts === today) cls += " is-today";
      if (pFrom !== null && ts >= pFrom && ts <= pTo) {
        cls += " is-in";
        if (ts === pFrom) cls += " is-from";
        if (ts === pTo) cls += " is-to";
        if (pFrom === pTo) cls += " is-single";
      }
      if (pickStart !== null && ts === dayStart(pickStart)) cls += " is-anchor";
      html += '<button type="button" class="' + cls + '" data-ts="' + ts + '">' + d + '</button>';
    }
    html += "</div>";
    var wasPicking = calBox.classList.contains("is-picking");
    calBox.innerHTML = html;
    if (wasPicking) calBox.classList.add("is-picking");

    Array.prototype.forEach.call(calBox.querySelectorAll("[data-nav]"), function (b) {
      b.addEventListener("click", function (e) {
        e.stopPropagation();
        var delta = parseInt(b.getAttribute("data-nav"), 10);
        var d2 = new Date(calMonth);
        calMonth = new Date(d2.getFullYear(), d2.getMonth() + delta, 1).getTime();
        renderCal();
      });
    });

    Array.prototype.forEach.call(calBox.querySelectorAll("[data-ts]"), function (b) {
      b.addEventListener("click", function (e) {
        e.stopPropagation();    // 重绘会让本节点脱离 DOM，不拦的话会被当成「点了外面」
        var ts = parseInt(b.getAttribute("data-ts"), 10);
        if (pickStart === null) {
          // 只记起点，区间先不动 —— 点一下就变成单日会让人以为"选完了"
          pickStart = ts;
          if (calBox) calBox.classList.add("is-picking");
          updatePreview(ts);
          return;
        }
        if (pickStart === ts) {
          // 再点同一个日子 = 单日
          pickStart = null;
          setRange(ts, ts);
          closePanel();
          return;
        }
        var a = pickStart, c = ts;
        pickStart = null;
        setRange(Math.min(a, c), Math.max(a, c));
        closePanel();
      });

      // 悬停预览：只改 class，不重建 DOM
      b.addEventListener("mouseenter", function () {
        if (pickStart === null) return;
        updatePreview(parseInt(b.getAttribute("data-ts"), 10));
      });
    });
  }

  /* 只改 class 的预览：pickStart 到 hoverTs 之间的格子连成一段 */
  function updatePreview(hoverTs) {
    if (pickStart === null) return;
    var a = dayStart(Math.min(pickStart, hoverTs));
    var b = dayStart(Math.max(pickStart, hoverTs));
    var cells = calBox.querySelectorAll(".sbar-cell[data-ts]");
    Array.prototype.forEach.call(cells, function (c) {
      var ts = parseInt(c.getAttribute("data-ts"), 10);
      c.classList.remove("is-in", "is-from", "is-to", "is-single", "is-anchor");
      if (ts >= a && ts <= b) {
        c.classList.add("is-in");
        if (ts === a) c.classList.add("is-from");
        if (ts === b) c.classList.add("is-to");
        if (a === b) c.classList.add("is-single");
      }
      if (ts === dayStart(pickStart)) c.classList.add("is-anchor");
    });
  }

  function openPanel() {
    panel.hidden = false;
    bar.classList.add("is-open");
    renderQuick();
    renderCal();
  }
  function closePanel() {
    panel.hidden = true;
    bar.classList.remove("is-open");
    renderTree();
  }

  dateBtn.addEventListener("click", function () {
    if (panel.hidden) openPanel(); else closePanel();
  });

  /* ---------------- 3. 搜索 ---------------- */

  function matchKeyword(item, kw) {
    if (!kw) return true;
    var hay = (item.title + " " + item.text + " " + item.lane).toLowerCase();
    return kw.split(/\s+/).every(function (w) { return hay.indexOf(w) >= 0; });
  }

  function matchTime(item) {
    if (range.from === null) return true;
    if (item.time === null) return false;
    return item.time >= range.from && item.time <= range.to;
  }

  function currentResults() {
    var kw = norm(input.value).toLowerCase();
    return INDEX.filter(function (it) {
      return matchKeyword(it, kw) && matchTime(it);
    });
  }

  /* ---------------- 4. 树形结果 ---------------- */

  function esc(s) {
    return String(s).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }

  function hi(text) {
    var kw = norm(input.value);
    if (!kw) return esc(text);
    var words = kw.split(/\s+/).filter(Boolean).map(function (w) {
      return w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    });
    if (!words.length) return esc(text);
    var re = new RegExp("(" + words.join("|") + ")", "gi");
    return esc(text).replace(re, '<mark>$1</mark>');
  }

  var collapsed = {};   // 分组折叠状态

  function renderTree() {
    var hasQuery = norm(input.value) !== "" || range.from !== null;
    if (!hasQuery) { tree.hidden = true; tree.innerHTML = ""; return; }

    var res = currentResults();
    tree.hidden = false;

    if (!res.length) {
      tree.innerHTML = '<div class="sbar-empty">没有匹配的条目' +
        (range.from !== null ? '（时间范围内）' : '') + '</div>';
      return;
    }

    // 按 lane 分组，保持出现顺序
    var order = [], groups = {};
    res.forEach(function (it) {
      var key = it.kind + "::" + it.lane;
      if (!groups[key]) { groups[key] = { lane: it.lane, kind: it.kind, items: [] }; order.push(key); }
      groups[key].items.push(it);
    });

    var html = '<div class="sbar-sum">找到 <b>' + res.length + '</b> 条' +
      (range.from !== null ? ' · 时间范围内' : '') + '</div>';

    order.forEach(function (key) {
      var g = groups[key];
      var isCollapsed = collapsed[key] === true;
      html += '<div class="sbar-group' + (isCollapsed ? " is-collapsed" : "") + '" data-group="' + esc(key) + '">' +
        '<button type="button" class="sbar-gh">' +
        '<span class="sbar-caret2">' + (isCollapsed ? "▸" : "▾") + '</span>' +
        '<span class="sbar-gn">' + esc(g.lane) + '</span>' +
        '<span class="sbar-gc">' + g.items.length + '</span>' +
        '</button><div class="sbar-gb">';

      g.items.forEach(function (it, i) {
        html += '<button type="button" class="sbar-item" data-g="' + esc(key) + '" data-i="' + i + '">' +
          '<span class="sbar-dot ' + (it.kind === "ref" ? "is-ref" : "") + '"></span>' +
          '<span class="sbar-t">' + hi(it.title) + '</span>' +
          (it.text ? '<span class="sbar-sub">' + hi(it.text) + '</span>' : '') +
          '</button>';
      });
      html += "</div></div>";
    });

    tree.innerHTML = html;

    // 分组折叠
    Array.prototype.forEach.call(tree.querySelectorAll(".sbar-gh"), function (b) {
      b.addEventListener("click", function () {
        var g = b.parentElement;
        var key = g.getAttribute("data-group");
        collapsed[key] = !(collapsed[key] === true);
        renderTree();
      });
    });

    // 点条目跳到对应位置
    Array.prototype.forEach.call(tree.querySelectorAll(".sbar-item"), function (b) {
      b.addEventListener("click", function () {
        var key = b.getAttribute("data-g");
        var idx = parseInt(b.getAttribute("data-i"), 10);
        var g = groups[key];
        if (!g || !g.items[idx]) return;
        jumpTo(g.items[idx].el);
      });
    });
  }

  /* ---------------- 5. 跳到条目 ---------------- */

  function jumpTo(el) {
    if (!el) return;
    // 折叠着的先展开
    var fold = el.closest ? el.closest(".lsec--fold") : null;
    if (fold && !fold.classList.contains("is-open")) {
      fold.classList.add("is-open");
    }
    var hiddenView = el.closest(".view[hidden], [hidden]");
    if (hiddenView && hiddenView.id) {
      var tab = document.querySelector('.tab[data-view="' + hiddenView.id + '"]');
      if (tab) tab.click();
    }
    setTimeout(function () {
      el.scrollIntoView({ block: "center", behavior: "smooth" });
      el.classList.add("is-flash");
      setTimeout(function () { el.classList.remove("is-flash"); }, 1600);
    }, 80);
  }

  /* ---------------- 6. 事件 ---------------- */

  var t = null;
  input.addEventListener("input", function () {
    clearTimeout(t);
    t = setTimeout(renderTree, 90);
  });
  input.addEventListener("focus", function () {
    if (norm(input.value) !== "" || range.from !== null) renderTree();
  });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") {
      if (!panel.hidden) { closePanel(); return; }
      if (!tree.hidden) { input.value = ""; renderTree(); }
    }
  });
  document.addEventListener("click", function (e) {
    var el = e.target;
    if (el && el.nodeType === 1) {
      if (bar.contains(el) || (panel && panel.contains(el)) || (tree && tree.contains(el))) return;
    }
    if (!panel.hidden) closePanel();
  });

  // 初始
  renderQuick();
  renderCal();
})();
