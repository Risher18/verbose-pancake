<script>
/* ================================================================
   定位表 → 液态玻璃卡片堆（滚轮 / 方向键 / 圆点翻页 + 卡片内编辑）
   ----------------------------------------------------------------
   数据源还是原来那张 #pos-table：读它的行生成卡片，表格本身留作「列表」模式。
   编辑规则（这一版重做的重点）：
     · 点一下某个字段就进入编辑；改完必须点「保存」才写盘；
     · 翻页、切模式、滚轮、拖动都不会顺手保存 —— 有未保存改动时先拦下来；
     · 「取消」把这张卡恢复成改动前的样子，不发任何请求；
     · 保存成功后同时更新卡片与 #pos-table 对应单元格，两处永远一致。
   以前是 contenteditable + 失焦即存，于是「翻一下就保存」，想反悔已经晚了。
   ================================================================ */
(function () {
  var deck = document.getElementById("pos-deck");
  var dots = document.getElementById("pos-dots");
  var wrap = document.getElementById("pos-table-wrap");
  var table = document.getElementById("pos-table");
  var nowEl = document.getElementById("pos-deck-now");
  var totalEl = document.getElementById("pos-deck-total");
  var hint = document.getElementById("pos-hint");
  if (!deck || !table) return;

  /* 手机：卡片改成横向滑动，不再用 3D 堆叠那套 transform / 滚轮 / 拖动翻页。
     判断只看视口宽度，和 CSS 里 @media (max-width:720px) 保持一致。 */
  var MOBILE = !!(window.matchMedia && window.matchMedia("(max-width: 720px)").matches);

  var STATUS = {
    evidenced: { cls: "st-evidenced", label: "有证据" },
    self_reported: { cls: "st-self", label: "自述" },
    missing: { cls: "st-missing", label: "缺证据" }
  };
  var STATUS_ORDER = ["evidenced", "self_reported", "missing"];

  /* 表格里的占位文案不是数据：读进来会被当成「已经有证据」，卡片上就会显示一整句提示。 */
  function cleanEvidence(text) {
    var t = String(text == null ? "" : text).trim();
    if (!t || t === "—" || t === "-" || t.indexOf("还没有证据") === 0) return "";
    return t;
  }

  function cleanMissing(text) {
    var t = String(text == null ? "" : text).trim();
    if (!t || t === "—" || t === "-" || t === "点这里补") return "";
    return t;
  }

  function cellText(td) {
    if (!td) return "";
    var span = td.querySelector(".cell-edit");
    return ((span || td).textContent || "").trim();
  }

  function readRows() {
    var out = [];
    var rows = table.querySelectorAll("tbody tr");
    Array.prototype.forEach.call(rows, function (tr) {
      var td = tr.querySelectorAll("td");
      if (td.length < 6) return;
      var sel = td[3].querySelector("select");
      out.push({
        id: (td[0].textContent || "").trim(),
        dim: (td[1].textContent || "").trim(),
        claim: cellText(td[2]),
        status: sel ? sel.value : "self_reported",
        evidence: cleanEvidence(cellText(td[4])),
        missing: cleanMissing(cellText(td[5]))
      });
    });
    return out;
  }

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }

  var data = [];
  var cards = [];
  var cur = 0;
  var locked = 0;
  var draft = null;   // { item, card, original:{}, values:{}, status }

  function toast(text) {
    if (window.__XZ_TOAST) window.__XZ_TOAST(text);
  }

  function savePositioning(id, fields, done) {
    if (typeof window.__XZ_SAVE_POSITIONING !== "function") {
      // 单文件版：口径和 .chg-undo 一致 —— 能看见，但改不了
      done(new Error("单文件版是只读快照：改数据要服务端版（一键启动服务.bat）。"));
      return;
    }
    window.__XZ_SAVE_POSITIONING(id, fields, done);
  }

  /* ---- 卡片长什么样 ---- */
  function renderCard(item, i) {
    var card = document.createElement("article");
    card.className = "pos-card";
    card.setAttribute("data-pos-id", item.id);
    var st = STATUS[item.status] || STATUS.self_reported;
    var options = STATUS_ORDER.map(function (key) {
      return '<option value="' + key + '"' + (key === item.status ? " selected" : "") +
        ">" + STATUS[key].label + "</option>";
    }).join("");
    card.innerHTML =
      '<div class="pc-top"><span class="pc-id">' + esc(item.id) + "</span>" +
        '<span class="pc-dim">' + esc(item.dim) + "</span>" +
        '<span class="pc-dirty" hidden>未保存</span>' +
        '<span class="pc-idx">' + (i + 1) + " / " + data.length + "</span></div>" +
      '<h3 class="pc-claim pc-field" data-field="claim" data-raw="' + esc(item.claim) +
        '" title="点一下就能改">' + esc(item.claim) + "</h3>" +
      '<div class="pc-rows">' +
        '<div class="pc-row"><span class="pc-k">状态</span>' +
          '<span class="pc-v"><select class="stsel stsel-card" title="改完记得点保存">' +
            options + "</select></span></div>" +
        '<div class="pc-row"><span class="pc-k">证据</span>' +
          '<span class="pc-v pc-field' + (item.evidence ? "" : " is-muted") +
            '" data-field="evidence" data-raw="' + esc(item.evidence) + '" title="点一下就能改">' +
            esc(item.evidence || "点这里补") + "</span></div>" +
        '<div class="pc-row"><span class="pc-k">缺什么</span>' +
          '<span class="pc-v pc-field' + (item.missing ? "" : " is-muted") +
            '" data-field="missing" data-raw="' + esc(item.missing) + '" title="点一下就能改">' +
            esc(item.missing || "点这里补") + "</span></div>" +
      "</div>" +
      '<div class="pc-editbar" hidden>' +
        '<span class="pc-edit-hint">改完点「保存」才会写进去</span>' +
        '<button type="button" class="pc-save">保存</button>' +
        '<button type="button" class="pc-cancel ghost">取消</button>' +
      "</div>" +
      '<div class="pc-next"><span>' + (i + 1) + " / " + data.length + "</span>" +
        "<span>" + (i < data.length - 1 ? "下一张 ↓" : "已是最后一张") + "</span></div>";
    return card;
  }

  function buildAll() {
    if (draft) return;               // 正在改的那张不许被重建冲掉
    data = readRows();
    if (totalEl) totalEl.textContent = String(data.length);
    deck.innerHTML = "";
    if (dots) dots.innerHTML = "";
    cards = data.map(function (item, i) {
      var card = renderCard(item, i);
      deck.appendChild(card);
      return card;
    });
    if (dots) {
      cards.forEach(function (_, i) {
        var dot = document.createElement("i");
        dot.setAttribute("role", "button");
        dot.setAttribute("aria-label", "第 " + (i + 1) + " 条");
        dot.title = "第 " + (i + 1) + " 条";
        dot.addEventListener("click", function () { go(i); });
        dots.appendChild(dot);
      });
    }
    cur = Math.max(0, Math.min(cur, Math.max(0, cards.length - 1)));
  }

  /* ---- 堆叠变换：当前卡片在最前，后面的向下错位、缩小、变暗 ---- */
  function paint() {
    if (MOBILE) return;
    cards.forEach(function (card, i) {
      var off = i - cur;
      if (off < 0) {
        card.style.transform = "translateY(-42%) scale(0.9) rotateX(24deg)";
        card.style.opacity = "0";
        card.style.filter = "blur(2px)";
        card.style.zIndex = "1";
        card.style.pointerEvents = "none";
        return;
      }
      var y = off * 26;
      var sc = 1 - Math.min(off, 4) * 0.035;
      var rot = Math.min(off, 4) * 1.4;
      var op = off === 0 ? 1 : Math.max(0.16, 0.5 - off * 0.1);
      card.style.transform = "translateY(" + y + "px) scale(" + sc + ") rotateX(" + rot + "deg)";
      card.style.opacity = String(op);
      card.style.filter = off === 0 ? "none" : "brightness(" + (1 - Math.min(off, 4) * 0.18) + ")";
      card.style.zIndex = String(200 - off);
      card.style.pointerEvents = off === 0 ? "auto" : "none";
    });
    if (nowEl) nowEl.textContent = String(cards.length ? cur + 1 : 0);
    if (dots) {
      Array.prototype.forEach.call(dots.children, function (d, i) {
        d.classList.toggle("on", i === cur);
      });
    }
  }

  function warnDirty() {
    var card = draft && draft.card;
    if (card) {
      card.classList.remove("is-warn");
      void card.offsetWidth;               // 重启动画
      card.classList.add("is-warn");
      var bar = card.querySelector(".pc-editbar");
      if (bar) {
        bar.hidden = false;
        var msg = bar.querySelector(".pc-err");
        if (msg) msg.textContent = "这张还有没保存的改动：先点「保存」或「取消」再翻页";
      }
    }
    toast("这张还有没保存的改动：先点「保存」或「取消」再翻页");
  }

  function go(i) {
    if (draft) { warnDirty(); return; }   // 翻页绝不顺手保存
    cur = Math.max(0, Math.min(cards.length - 1, i));
    paint();
    if (hint && cur > 0) hint.classList.add("is-gone");
  }

  /* ---- 卡片里改字段：先进入编辑态，保存才落盘 ---- */
  function inputFor(field, value) {
    var el;
    if (field === "claim") {
      el = document.createElement("input");
      el.type = "text";
    } else {
      el = document.createElement("textarea");
      el.rows = 2;
    }
    el.className = "pc-input";
    el.value = value || "";
    el.setAttribute("spellcheck", "false");
    return el;
  }

  function setBar(card, state, message) {
    var bar = card.querySelector(".pc-editbar");
    if (!bar) return;
    bar.hidden = false;
    bar.classList.toggle("is-saving", state === "saving");
    var saveBtn = bar.querySelector(".pc-save");
    var cancelBtn = bar.querySelector(".pc-cancel");
    if (saveBtn) {
      saveBtn.disabled = state === "saving";
      saveBtn.textContent = state === "saving" ? "保存中…" : "保存";
    }
    if (cancelBtn) cancelBtn.disabled = state === "saving";
    var err = bar.querySelector(".pc-err");
    if (!err) {
      err = document.createElement("span");
      err.className = "pc-err";
      bar.appendChild(err);
    }
    err.textContent = message || "";
  }

  function startEdit(item, card, focusField) {
    if (draft) return;                       // 一次只改一张
    var fields = card.querySelectorAll("[data-field]");
    if (!fields.length) return;
    draft = { item: item, card: card, original: {}, values: {}, status: item.status };
    Array.prototype.forEach.call(fields, function (node) {
      var field = node.getAttribute("data-field");
      var raw = node.getAttribute("data-raw") || "";
      draft.original[field] = raw;
      draft.values[field] = raw;
      var input = inputFor(field, raw);
      input.addEventListener("input", function () { draft.values[field] = input.value; });
      input.addEventListener("keydown", function (e) {
        if (e.key === "Enter" && field === "claim") { e.preventDefault(); saveEdit(); }
        if (e.key === "Escape") { e.preventDefault(); cancelEdit(); }
      });
      node.textContent = "";
      node.appendChild(input);
      node.classList.add("is-editing");
      if (field === focusField) {
        setTimeout(function () {
          try {
            input.focus();
            if (input.select) input.select();
          } catch (e) {}
        }, 20);
      }
    });
    card.classList.add("is-editing");
    var dirty = card.querySelector(".pc-dirty");
    if (dirty) {
      dirty.hidden = false;
      dirty.textContent = "编辑中";
    }
    setBar(card, "idle", "");
    if (hint) hint.textContent = "改完点「保存」才会写进去；「取消」回到改动前。";
  }

  function dirtyFields() {
    if (!draft) return {};
    var out = {};
    Object.keys(draft.values).forEach(function (field) {
      if ((draft.values[field] || "") !== (draft.original[field] || "")) {
        out[field] = draft.values[field];
      }
    });
    return out;
  }

  function endEdit() {
    if (!draft) return;
    var card = draft.card;
    card.classList.remove("is-editing", "is-warn");
    var dirty = card.querySelector(".pc-dirty");
    if (dirty) { dirty.hidden = true; dirty.textContent = "未保存"; }
    var bar = card.querySelector(".pc-editbar");
    if (bar) { bar.hidden = true; bar.classList.remove("is-saving"); }
    draft = null;
    if (hint) hint.textContent = "点一下卡片就能改，改完点「保存」 · 滚轮 / ↑↓ 翻页 · 「列表」看全表";
  }

  function cancelEdit() {
    if (!draft) return;
    var item = draft.item;
    var oldCard = draft.card;
    var index = data.indexOf(item);
    draft = null;                            // 先清掉，renderCard 才不会被拦
    var fresh = renderCard(item, index);     // 用未改动的数据重画这张，等于「取消」
    deck.replaceChild(fresh, oldCard);
    cards[index] = fresh;
    paint();
    toast("已取消，这张卡片回到改动前");
  }

  /* 保存成功后：卡片与 #pos-table 一起更新（表格是唯一数据源） */
  function evidenceText(entry) {
    var list = entry.evidence || [];
    var parts = list.slice(0, 2).map(function (ev) {
      return (ev.kind || "") + "：" + (ev.ref || "");
    });
    return parts.join("；") + (list.length > 2 ? "…" : "");
  }

  function syncTable(item) {
    var tr = table.querySelector('tr[data-pos-id="' + item.id + '"]');
    if (!tr) return;
    var td = tr.querySelectorAll("td");
    var set = function (node, text) {
      if (!node) return;
      var span = node.querySelector(".cell-edit");
      if (span) {
        span.textContent = text;
        span.setAttribute("data-tip", text);
      } else {
        node.textContent = text;
      }
    };
    set(td[2], item.claim);
    var sel = td[3] && td[3].querySelector("select");
    if (sel) sel.value = item.status;
    set(td[4], item.evidence || "—");
    set(td[5], item.missing || "—");
  }

  function adopt(entry) {
    var item = null;
    data.forEach(function (d) { if (d.id === entry.id) item = d; });
    if (!item) { buildAll(); paint(); return; }
    item.claim = entry.claim || item.claim;
    item.status = entry.status || item.status;
    item.evidence = evidenceText(entry);
    item.missing = (entry.missing || []).join("、");
    syncTable(item);
    var index = data.indexOf(item);
    var fresh = renderCard(item, index);
    deck.replaceChild(fresh, cards[index]);
    cards[index] = fresh;
    paint();
  }

  function saveEdit() {
    if (!draft) return;
    var item = draft.item;
    var card = draft.card;
    var fields = dirtyFields();
    var status = card.querySelector(".stsel-card");
    if (status && status.value !== draft.status) fields.status = status.value;
    if (!Object.keys(fields).length) {
      toast("没有改动，不用保存");
      endEdit();
      return;
    }
    setBar(card, "saving", "");
    savePositioning(item.id, fields, function (err, payload) {
      if (err) {
        var reason = (err && err.message) ? err.message : String(err);
        setBar(card, "error", reason.indexOf("单文件版") >= 0 ? reason : ("没保存成：" + reason));
        return;
      }
      var entry = null;
      try {
        var list = (payload && payload.report && payload.report.positioning) || [];
        list.forEach(function (row) { if (row.id === item.id) entry = row; });
      } catch (e) {}
      if (!entry) {
        entry = { id: item.id, claim: fields.claim || item.claim, status: fields.status || item.status,
                  evidence: fields.evidence ? [{ kind: "说明", ref: fields.evidence }] : [],
                  missing: fields.missing ? [fields.missing] : [] };
      }
      adopt(entry);
      endEdit();
      toast((payload && payload.summary) ? payload.summary : ("已保存 " + item.id));
    });
  }

  /* ---- 滚轮：节流，且不劫持页面滚动（到两端就放行） ---- */
  deck.addEventListener("wheel", function (e) {
    if (MOBILE) return;
    if (draft) {
      // 正在改：滚轮留给输入框；但要让用户知道「翻不过去是因为没保存」
      if (e.target && e.target.closest && e.target.closest(".pc-input")) return;
      e.preventDefault();
      warnDirty();
      return;
    }
    var now = Date.now();
    if (now - locked < 420) { e.preventDefault(); return; }
    var dir = e.deltaY > 0 ? 1 : -1;
    var next = cur + dir;
    if (next < 0 || next > cards.length - 1) return;  // 到头了让页面自己滚
    e.preventDefault();
    locked = now;
    go(next);
  }, { passive: false });

  /* ---- 方向键 ---- */
  document.addEventListener("keydown", function (e) {
    var page = document.getElementById("page-position");
    if (!page || page.hidden) return;
    if (MOBILE) return;
    // 列表模式下没有卡片可翻，别把方向键抢走
    if (deck.classList.contains("is-list")) return;
    // 正在输入时，方向键归光标用，不要翻卡
    var el = e.target;
    var typing = el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" ||
      el.tagName === "SELECT" || el.isContentEditable ||
      (el.closest && el.closest("[contenteditable='true'], .cell-edit")));
    if (typing) return;
    // 有弹层开着时也别翻卡
    if (document.querySelector(".smask:not([hidden]), .dmask:not([hidden]), .cmask:not([hidden]), .exmask:not([hidden])")) return;
    if (e.key === "Escape" && draft) { e.preventDefault(); cancelEdit(); return; }
    if (e.key === "ArrowDown" || e.key === "ArrowRight") { e.preventDefault(); go(cur + 1); }
    if (e.key === "ArrowUp" || e.key === "ArrowLeft") { e.preventDefault(); go(cur - 1); }
  });

  /* ---- 拖动卡片翻页 ---- */
  var dragY = null;
  var dragTarget = null;
  function interactive(node) {
    return !!(node && node.closest &&
      node.closest("input, textarea, select, button, [contenteditable='true'], .pc-field"));
  }
  deck.addEventListener("pointerdown", function (e) {
    if (MOBILE) return;
    if (draft || interactive(e.target)) { dragY = null; return; }
    dragY = e.clientY;
    dragTarget = e.target;
  });
  deck.addEventListener("pointerup", function (e) {
    if (dragY === null) return;
    var dy = e.clientY - dragY;
    dragY = null;
    if (Math.abs(dy) > 40) go(cur + (dy < 0 ? 1 : -1));
  });
  deck.addEventListener("pointercancel", function () { dragY = null; });

  /* ---- 卡片里点字段 → 进入编辑；点保存/取消 ---- */
  deck.addEventListener("click", function (e) {
    var saveBtn = e.target.closest && e.target.closest(".pc-save");
    if (saveBtn) { e.preventDefault(); saveEdit(); return; }
    var cancelBtn = e.target.closest && e.target.closest(".pc-cancel");
    if (cancelBtn) { e.preventDefault(); cancelEdit(); return; }
    var field = e.target.closest && e.target.closest("[data-field]");
    if (!field) return;
    if (e.target.closest("input, textarea, select")) return;
    var card = field.closest(".pos-card");
    var item = null;
    var id = card ? card.getAttribute("data-pos-id") : "";
    data.forEach(function (d) { if (d.id === id) item = d; });
    if (!card || !item) return;
    if (draft && draft.card !== card) { warnDirty(); return; }
    if (draft) return;
    startEdit(item, card, field.getAttribute("data-field"));
  });

  deck.addEventListener("change", function (e) {
    var sel = e.target.closest && e.target.closest(".stsel-card");
    if (!sel) return;
    var card = sel.closest(".pos-card");
    if (!card) return;
    var id = card.getAttribute("data-pos-id");
    var item = null;
    data.forEach(function (d) { if (d.id === id) item = d; });
    if (!item) return;
    if (!draft) startEdit(item, card, "");
    var dirty = card.querySelector(".pc-dirty");
    if (dirty) { dirty.hidden = false; dirty.textContent = "未保存"; }
    setBar(card, "idle", "状态改了：点「保存」才会写进去");
  });

  /* ---- 卡片 / 列表切换 ---- */
  var modeBtns = document.querySelectorAll("[data-posmode]");
  Array.prototype.forEach.call(modeBtns, function (b) {
    b.addEventListener("click", function () {
      var mode = b.getAttribute("data-posmode");
      if (draft && mode === "list") { warnDirty(); return; }   // 切模式也不顺手保存
      try { localStorage.setItem("xianzuo-posmode", mode); } catch (e) {}
      Array.prototype.forEach.call(modeBtns, function (x) { x.classList.toggle("on", x === b); });
      deck.classList.toggle("is-list", mode === "list");
      if (wrap) wrap.classList.toggle("is-list", mode === "list");
      var bar = document.querySelector(".pos-deck-bar");
      if (bar) bar.classList.toggle("is-list", mode === "list");
      var dotBox = document.getElementById("pos-dots");
      if (dotBox) dotBox.style.display = mode === "list" ? "none" : "flex";
      if (hint) hint.style.display = mode === "list" ? "none" : "block";
    });
  });

  if (MOBILE) deck.classList.add("is-scroll");
  buildAll();
  paint();

  /* 表格变了（新增一行 / 删一行）就重建卡片 —— 否则做完一件事卡片要等刷新才出现。
     只监听 childList：改单元格文本不该触发重建（以前 subtree:true 会把正在编辑的卡冲掉）。 */
  var tbody = table.querySelector("tbody");
  if (tbody) {
    var pending = null;
    var refresh = function () {
      if (draft) return;
      clearTimeout(pending);
      pending = setTimeout(function () {
        buildAll();
        paint();
      }, 90);
    };
    if (window.MutationObserver) {
      new MutationObserver(refresh).observe(tbody, { childList: true });
    }
    tbody.addEventListener("change", refresh);
    window.xianzuoDeck = { refresh: refresh, save: saveEdit, cancel: cancelEdit };
  }

  /* 恢复上次看的模式（卡片 / 列表）：保存后重载不该把它重置 */
  (function restorePosMode() {
    var saved = "";
    try { saved = localStorage.getItem("xianzuo-posmode") || ""; } catch (e) {}
    if (saved !== "list") return;
    Array.prototype.forEach.call(document.querySelectorAll("[data-posmode]"), function (x) {
      x.classList.toggle("on", x.getAttribute("data-posmode") === "list");
    });
    deck.classList.add("is-list");
    if (wrap) wrap.classList.add("is-list");
    var bar = document.querySelector(".pos-deck-bar");
    if (bar) bar.classList.add("is-list");
    var hint = document.getElementById("pos-hint");
    if (hint) hint.hidden = true;
  })();
})();
</script>

<script>
/* 课表原文折叠：默认收起，只留一行摘要 */
(function () {
  var box = document.querySelector(".timetable");
  var ta = document.getElementById("tt-text");
  if (!box || !ta) return;
  var lines = (ta.value || "").split("\n").filter(function (l) { return l.trim(); }).length;
  var bar = document.createElement("div");
  bar.className = "tt-collapse-bar";
  bar.innerHTML = '<span class="tt-collapse-sum">已导入 ' + lines +
    ' 行课表<span class="tt-collapse-hint">查看 / 编辑原文</span></span>' +
    '<span class="tt-plus"><svg class="tt-eye" viewBox="0 0 24 24" width="19" height="19" fill="none" stroke="currentColor" stroke-width="1.15" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path class="eye-shut" d="M3.2 13.4c3 2.4 13.6 2.4 17.6 0"/><path class="eye-open" d="M2.4 12c2.7-3.9 6.1-5.9 9.6-5.9s6.9 2 9.6 5.9c-2.7 3.9-6.1 5.9-9.6 5.9S5.1 15.9 2.4 12z"/><circle class="eye-pupil" cx="12" cy="12" r="2.7"/></svg></span>';

  var body = document.createElement("div");
  body.className = "tt-collapse-body";
  // 把原来的文本框与按钮搬进折叠体
  var moved = [];
  Array.prototype.forEach.call(box.children, function (c) {
    if (c.tagName === "TEXTAREA" || (c.classList && (c.classList.contains("paste-row") || c.classList.contains("tt-row")))) {
      moved.push(c);
    }
  });
  moved.forEach(function (c) { body.appendChild(c); });

  box.insertBefore(bar, box.firstChild);
  box.appendChild(body);

  bar.addEventListener("click", function () {
    var open = body.classList.toggle("is-open");
    bar.classList.toggle("is-open", open);   // 眼睛跟着睁/闭
    if (open) ta.focus();
  });
})();
</script>
