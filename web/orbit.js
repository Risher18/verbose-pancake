/* ================================================================
   素材库环形轨道：布局与交互
   ----------------------------------------------------------------
   页面里已有的 .board-row > .mcol×4（每列含 .mhd 名称和 .mdrop 卡片）
   不删不改结构，只：
     ① 把 4 个 .mcol 按极坐标摆到圆周上
     ② 在它们周围补上轨道弧、中心环、中心文字
     ③ 右侧建一个内容区，点击节点时把对应 .mdrop 的卡片搬过去

   拖拽仍然可用（卡片在右侧列表里拖，逻辑沿用原脚本）。
   ================================================================ */
(function () {
  var board = document.querySelector("#page-board .board");
  if (!board) return;

  var row = board.querySelector(".board-row");
  if (!row) return;

  var cols = Array.prototype.slice.call(row.querySelectorAll(".mcol"));
  if (!cols.length) return;

  /* ---------------- ① 补装饰节点 ---------------- */

  var particles = document.createElement("div");
  particles.className = "board-particles";
  var COLORS = ["#ef4444", "#3b82f6", "#22c55e", "#8b5cf6", "#f59e0b"];
  for (var i = 0; i < 26; i++) {
    var dot = document.createElement("i");
    dot.style.left = (4 + Math.random() * 92).toFixed(2) + "%";
    dot.style.top = (4 + Math.random() * 92).toFixed(2) + "%";
    dot.style.background = COLORS[i % COLORS.length];
    dot.style.animationDelay = (Math.random() * 9).toFixed(1) + "s";
    dot.style.opacity = (0.25 + Math.random() * 0.45).toFixed(2);
    particles.appendChild(dot);
  }
  row.appendChild(particles);

  /* 高亮弧：SVG 圆弧。半径 46（viewBox 100），周长 289；
     画 22% 的一段（约 79 长），其余留空。 */
  var arc = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  arc.setAttribute("class", "board-orbit-arc");
  arc.setAttribute("viewBox", "0 0 100 100");
  arc.setAttribute("aria-hidden", "true");
  arc.innerHTML =
    '<defs><linearGradient id="arcGrad" x1="0" y1="0" x2="1" y2="1">' +
    '<stop offset="0%" stop-color="#8b5cf6" stop-opacity="0.15"/>' +
    '<stop offset="35%" stop-color="#8b5cf6" stop-opacity="0.85"/>' +
    '<stop offset="70%" stop-color="#38bdf8" stop-opacity="0.95"/>' +
    '<stop offset="100%" stop-color="#38bdf8" stop-opacity="0.10"/>' +
    '</linearGradient></defs>' +
    '<circle cx="50" cy="50" r="46" fill="none" stroke="url(#arcGrad)" ' +
    'stroke-width="1.6" stroke-linecap="round" ' +
    'stroke-dasharray="64 225" transform="rotate(-122 50 50)"/>';
  row.appendChild(arc);

  var glow = document.createElement("div");
  glow.className = "board-core-glow";
  row.appendChild(glow);

  var core = document.createElement("div");
  core.className = "board-core";
  row.appendChild(core);

  var centerTxt = document.createElement("div");
  centerTxt.className = "board-center-txt";
  row.appendChild(centerTxt);

  /* ---------------- ② 圆周定位 ---------------- */

  function layout() {
    var n = cols.length;
    var R = 41;                        // 半径（百分比，相对方形轨道）
    cols.forEach(function (col, i) {
      // 从正上方开始顺时针
      var ang = -Math.PI / 2 + i * (2 * Math.PI / n);
      var x = 50 + R * Math.cos(ang);
      var y = 50 + R * Math.sin(ang);
      col.style.left = x.toFixed(2) + "%";
      col.style.top = y.toFixed(2) + "%";
      // conic-gradient 的 0deg 也是正上方顺时针，所以两者的角度直接对应
      col.dataset.deg = String((i * 360) / n);
    });
  }

  /* 把高亮弧转到某个角度。渐变画在 200~296deg（中心 248），
     转 rotate(deg - 248) 就让弧的中心对准该节点。 */
  /* SVG 的 0° 在 3 点钟、conic 的 0° 在 12 点钟，两者差 90°；
     再叠上 dash 起点与弧长一半，实测「弧心 = rotate + 28」，
     所以 rotate(deg - 28) 能让弧心对准任意节点（28 是实测校准值，不是算出来的）。 */
  var ARC_CENTER = -2;
  function pointArc(deg) {
    if (!arc) return;
    arc.style.transform = "rotate(" + (deg - ARC_CENTER) + "deg)";
  }

  /* ---------------- ③ 右侧内容区 ---------------- */

  /* ---- 视图切换：环形 / 看板（看板=原来的四列） ---- */
  var modeBar = document.createElement("div");
  modeBar.className = "board-mode";
  modeBar.innerHTML =
    '<button type="button" class="is-on" data-mode="orbit">环形</button>' +
    '<button type="button" data-mode="board">看板</button>';
  board.insertBefore(modeBar, board.firstChild);

  Array.prototype.forEach.call(modeBar.querySelectorAll("[data-mode]"), function (b) {
    b.addEventListener("click", function () {
      var mode = b.getAttribute("data-mode");
      Array.prototype.forEach.call(modeBar.querySelectorAll("[data-mode]"), function (x) {
        x.classList.toggle("is-on", x === b);
      });
      board.classList.toggle("is-board", mode === "board");
      if (mode === "board") {
        syncLedgerFromDOM();
        // 看板模式下所有卡片回到各自列里
        cols.forEach(function (col) {
          var name = colName(col);
          var drop = col.querySelector(".mdrop");
          if (!drop) return;
          ALL_CARDS.forEach(function (rec) {
            if (rec.col === name) drop.appendChild(rec.el);
          });
        });
      } else {
        syncLedgerFromDOM();          // 看板里拖过的，先按 DOM 校正台账
        refreshCounts();
        var act = row.querySelector(".mcol.is-active") || cols[0];
        setActive(act);
      }
      layout();
    });
  });

  /* 手机上默认「看板」：环形轨道要转着看、卡片还得拖进拖出，小屏上没有意义；
     看板就是四列列表，竖着滑最省事。 */
  var MOBILE = !!(window.matchMedia && window.matchMedia("(max-width: 720px)").matches);
  if (MOBILE) {
    var boardBtn = modeBar.querySelector('[data-mode="board"]');
    if (boardBtn) boardBtn.click();
  }

  var side = document.createElement("div");
  side.className = "board-side";
  side.innerHTML =
    '<div class="board-kicker">已归档的素材</div>' +
    '<h2 class="board-title" id="board-title"></h2>' +
    '<p class="board-sub" id="board-sub"></p>' +
    '<div class="board-list" id="board-list"></div>';
  board.appendChild(side);

  var elTitle = side.querySelector("#board-title");
  var elSub = side.querySelector("#board-sub");
  var elList = side.querySelector("#board-list");

  /* ---- 卡片台账：卡片在 DOM 里的位置会变（被搬进右侧列表），
     所以不能靠 querySelectorAll 找，开局记一次，之后都查这张表。 ---- */
  function colName(col) {
    var mhd = col.querySelector(".mhd");
    return (mhd ? mhd.textContent : "").replace(/[\d\s]/g, "").trim();
  }

  var ALL_CARDS = [];
  cols.forEach(function (col) {
    var name = colName(col);
    Array.prototype.forEach.call(col.querySelectorAll(".mcard"), function (el) {
      ALL_CARDS.push({ el: el, col: name });
    });
  });

  /* 节点上的数字统一从台账算。
     卡片的 DOM 会被搬进右侧列表，原来的 .mdrop 变空，
     任何「数 .mdrop 里卡片」的逻辑都会算成 0 —— 所以数字只能有一个来源：台账。 */
  var syncing = false;
  var dropTimer = null;
  /* 看板模式下，原脚本的拖放会把卡片移到别的 .mdrop 里；
     台账不会自动知道，所以要能从 DOM 反查一遍真实归属。 */
  function syncLedgerFromDOM() {
    ALL_CARDS.forEach(function (rec) {
      var colEl = rec.el.closest ? rec.el.closest(".mcol") : null;
      if (colEl) rec.col = colName(colEl);
    });
  }

  function refreshCounts() {
    if (syncing) return;
    syncing = true;
    syncLedgerFromDOM();
    cols.forEach(function (col) {
      var name = colName(col);
      var n = 0;
      for (var i = 0; i < ALL_CARDS.length; i++) {
        if (ALL_CARDS[i].col === name) n++;
      }
      var mc = col.querySelector(".mc");
      if (mc && mc.textContent !== String(n)) mc.textContent = String(n);
    });
    syncing = false;
  }

  var COPY = {
    "科技": ["动手做过的东西", "比赛、项目、开源库里留下的痕迹。评委看的是你能不能把它跑起来。"],
    "学业": ["成绩单上的数字", "不是证明你聪明，是标出哪几门该补。分数低的课往往正是卡住后续申请的那一环。"],
    "实践": ["校赛、院赛、训练营", "名次不重要，重要的是能说清你负责了哪一块、遇到了什么问题。"],
    "证书": ["能查到的资格", "四六级、资格证、竞赛等级——它们的作用是让「会」变成「可验证」。"],
    "竞赛": ["可以报名去打的比赛", "按你已有的能力排的，不是随便推。点开看门槛和截止。"],
    "能力": ["能力画像", "完成的任务越多越准。这里是推断，不是自我描述。"],
    "经历": ["做过的项目", "有产出的才算经历，没产出的只能算尝试。"],
    "资格": ["准入类的东西", "没有它连报名页都进不去的那种。"],
    "意愿": ["你想去的方向", "不是能力，是偏好。它不参与记事本的排序计算，只归档在这里帮你看清方向。"]
  };

  var DEFAULT_COPY = ["这一类素材", "归档在这里的条目，拖到别的分类可以重新归类。"];

  function setActive(col) {
    Array.prototype.forEach.call(cols, function (c) {
      c.classList.toggle("is-active", c === col);
    });

    var rawName = colName(col) || "素材";
    // 从台账里筛，而不是从 col 里找（卡片可能已经被搬到右侧列表了）
    var cards = ALL_CARDS.filter(function (x) { return x.col === rawName; });

    // 数字与弧都以台账为准
    refreshCounts();
    pointArc(parseFloat(col.dataset.deg || "0"));

    /* 看板模式：卡片必须留在各自的 .mdrop 里。
       之前这里照样搬进 #board-list，而看板下那个列表是 display:none，
       卡片就"消失"了 —— 这是拖动后卡片不见的真正原因。 */
    if (board.classList.contains("is-board")) {
      if (centerTxt) centerTxt.innerHTML = "";
      return;
    }

    // 中心文字
    centerTxt.innerHTML =
      "<b>" + esc(rawName) + "</b><span>" + cards.length + " 件</span>";

    // 右侧
    var copy = COPY[rawName] || DEFAULT_COPY;
    elTitle.textContent = copy[0];
    elSub.textContent = copy[1];

    elList.innerHTML = "";
    if (!cards.length) {
      elList.innerHTML = '<div class="board-empty">这一类还是空的。' +
        '在记事本里完成一件，或者把别的卡片拖进来。</div>';
      return;
    }
    cards.forEach(function (rec) {
      elList.appendChild(rec.el);     // 搬节点本身，draggable 与原始事件都还在
    });
  }

  function esc(s) {
    return String(s).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }

  /* ---------------- ④ 事件 ---------------- */

  cols.forEach(function (col) {
    col.addEventListener("click", function (e) {
      if (e.target.closest && e.target.closest(".mcard")) return;  // 卡片自己的点击不算切换
      setActive(col);
    });

    /* 拖放：拖到圆周上的节点就把卡片归到这一类。
       原来拖放目标是 .mdrop，但它为了环形布局被 display:none 了，收不到 drop。 */
    col.addEventListener("dragover", function (e) {
      if (!dragId) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = "move";
      col.classList.add("is-drop");
    });
    col.addEventListener("dragleave", function () {
      col.classList.remove("is-drop");
    });
    col.addEventListener("drop", function (e) {
      e.preventDefault();
      col.classList.remove("is-drop");
      var rec = null;
      for (var i = 0; i < ALL_CARDS.length; i++) {
        if (ALL_CARDS[i].el.dataset.id === dragId) { rec = ALL_CARDS[i]; break; }
      }
      if (!rec) return;
      rec.col = colName(col);
      rec.el.dataset.col = rec.col;
      syncLedgerFromDOM();
      refreshCounts();
      /* 不跳到目标分类 —— 拖完就跳走会让人丢失位置。
         留在当前分类，卡片因为归属变了会自然从列表里消失。 */
      var act0 = row.querySelector(".mcol.is-active") || cols[0];
      if (board.classList.contains("is-board")) {
        // 看板模式下卡片已经落在目标的 .mdrop 里，不需要动
        refreshCounts();
      } else {
        setActive(act0);
      }
    });

    // 悬停时高亮弧跟着转过去
    col.addEventListener("mouseenter", function () {
      pointArc(parseFloat(col.dataset.deg || "0"));
    });
    /* 移开时**不回弹**。
       之前加了「离开就弹回选中节点」，结果鼠标只要不贴着按钮、在环形区域里挪动，
       就会不停触发 mouseleave → 回弹 → 看起来像乱蹿。
       现在弧停在最后指向的节点，只有点击（setActive）才重新定位。 */
  });

  /* 拖拽换分类后刷新（原脚本会移动 .mcard 到别的 .mdrop） */
  /* 拖动中的卡片 id：原脚本走 dataTransfer，但拖拽中途可能读不到，
     这里自己记一份，drop 时用它查台账。 */
  var dragId = null;
  document.addEventListener("dragstart", function (e) {
    var card = e.target && e.target.closest ? e.target.closest(".mcard") : null;
    dragId = card ? card.dataset.id : null;
    if (card) card.classList.add("is-dragging");
    if (e.dataTransfer) {
      try { e.dataTransfer.setData("text/plain", dragId || ""); } catch (err) {}
      e.dataTransfer.effectAllowed = "move";
    }
  });
  document.addEventListener("dragend", function (e) {
    var card = e.target && e.target.closest ? e.target.closest(".mcard") : null;
    if (card) card.classList.remove("is-dragging");
    dragId = null;
    Array.prototype.forEach.call(cols, function (c) { c.classList.remove("is-drop"); });
    /* 等原脚本把节点移完，再从 DOM 反查台账 */
    setTimeout(function () {
      syncLedgerFromDOM();
      refreshCounts();
    }, 60);
  });

  /* 原脚本的 drop 会改 .mdrop 归属，这里也跟着同步台账 */
  document.addEventListener("drop", function (e) {
    setTimeout(function () {
      ALL_CARDS.forEach(function (rec) {
        var p = rec.el.parentElement;
        var colEl = p && p.closest ? p.closest(".mcol") : null;
        if (colEl) rec.col = colName(colEl);   // 被原脚本搬走了，跟着更新
      });
      /* 不再调 setActive —— 那会把卡片搬进右侧列表。
         这里只要数字对就行。 */
      refreshCounts();
    }, 40);
  });

  /* ---------------- 卡片点击 → 选分类 ---------------- */

  /* ---------------- 卡片点击 ----------------
     页面里已经有一套完整的编辑面板（#mat-mask「素材详情」），
     监听 document 的 click、点 .mcard 就打开，带标题/来源/分类/保存/删除。
     这里不要再加第二个面板 —— 之前加过，结果两个叠在一起，
     还把原有的挡住，表现为"卡片不能编辑"。 */

  /* ---------------- ⑤ 启动 ---------------- */

  layout();
  window.addEventListener("resize", layout);

  refreshCounts();

  /* 盯住节点上的数字：原脚本在「保存分类」后会按 .mdrop 里的卡片数重算，
     而卡片已经被搬到右侧列表，于是全变 0。这里一发现被改就按台账刷回来。 */
  if (window.MutationObserver) {
    var mo = new MutationObserver(function () { refreshCounts(); });
    cols.forEach(function (col) {
      var mc = col.querySelector(".mc");
      if (mc) mo.observe(mc, { childList: true, characterData: true, subtree: true });
    });

    /* 看板模式下，原脚本把卡片从一个 .mdrop 拖到另一个，
       数字要立刻跟上 —— 盯住每一列的 .mdrop 子节点变化。 */
    var moDrop = new MutationObserver(function () {
      clearTimeout(dropTimer);
      dropTimer = setTimeout(function () {
        syncLedgerFromDOM();
        refreshCounts();
      }, 30);
    });
    cols.forEach(function (col) {
      var drop = col.querySelector(".mdrop");
      if (drop) moDrop.observe(drop, { childList: true });
    });
  }

  // 默认选中卡片最多的那一类
  var best = cols[0];
  var bestN = -1;
  cols.forEach(function (c) {
    var nm = colName(c);
    var n = 0;
    for (var i = 0; i < ALL_CARDS.length; i++) if (ALL_CARDS[i].col === nm) n++;
    if (n > bestN) { bestN = n; best = c; }
  });
  setActive(best);
})();
