(function () {
  var statusEl = document.getElementById('status');
  var container = document.getElementById('container');
  var errorEl = document.getElementById('error');
  window.setDark = function (dark) {
    document.body.classList.toggle('dark', !!dark);
  };
  var pendingTerms = [];
  function applyHighlights() {
    if (!window.__hcsDocxReady || !pendingTerms.length) return;
    var root = document.getElementById('container');
    if (!root) return;
    var unique = [];
    pendingTerms.forEach(function (term) {
      if (typeof term === 'string' && term.length >= 2 && unique.indexOf(term.toLowerCase()) < 0) unique.push(term.toLowerCase());
    });
    unique = unique.slice(0, 20);
    if (!unique.length) return;
    var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
    var nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    nodes.forEach(function (node) {
      if (!node.nodeValue || !node.nodeValue.trim()) return;
      if (node.parentElement && node.parentElement.closest('mark.hcs-hit')) return;
      var value = node.nodeValue;
      var lower = value.toLowerCase();
      var hits = [];
      unique.forEach(function (term) {
        var from = 0;
        while (from < lower.length) {
          var at = lower.indexOf(term, from);
          if (at < 0) break;
          hits.push({ at: at, len: term.length });
          from = at + term.length;
        }
      });
      if (!hits.length) return;
      hits.sort(function (a, b) { return a.at - b.at || b.len - a.len; });
      var frag = document.createDocumentFragment();
      var cursor = 0;
      hits.forEach(function (hit) {
        if (hit.at < cursor) return;
        if (hit.at > cursor) frag.appendChild(document.createTextNode(value.slice(cursor, hit.at)));
        var mark = document.createElement('mark');
        mark.className = 'hcs-hit';
        mark.textContent = value.slice(hit.at, hit.at + hit.len);
        frag.appendChild(mark);
        cursor = hit.at + hit.len;
      });
      if (cursor < value.length) frag.appendChild(document.createTextNode(value.slice(cursor)));
      node.parentNode.replaceChild(frag, node);
    });
  }
  window.highlightTerms = function (terms) {
    pendingTerms = Array.isArray(terms) ? terms : [];
    if (window.__hcsDocxReady) applyHighlights();
  };
  var pendingFocus = '';
  function applyFocus() {
    if (!window.__hcsDocxReady || !pendingFocus) return;
    setTimeout(function () {
      var root = document.getElementById('container');
      if (!root) return;
      var needle = pendingFocus.replace(/\s+/g, '').slice(0, 24);
      var scrollTo = function (rect) {
        window.scrollTo(0, Math.max(0, window.scrollY + rect.top - window.innerHeight / 3));
      };
      // Prefer the paragraph that contains the displayed snippet over just any term.
      if (needle.length >= 4) {
        var marks = root.querySelectorAll('mark.hcs-hit');
        for (var i = 0; i < marks.length; i++) {
          var block = marks[i].closest('p, li, td, h1, h2, h3, h4, h5, h6, div');
          var blockText = block ? (block.textContent || '').replace(/\s+/g, '') : '';
          if (blockText.indexOf(needle) >= 0) { scrollTo(block.getBoundingClientRect()); return; }
        }
        var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
        while (walker.nextNode()) {
          var node = walker.currentNode;
          var value = (node.nodeValue || '').replace(/\s+/g, '');
          if (value.indexOf(needle) < 0) continue;
          var range = document.createRange();
          range.selectNodeContents(node);
          scrollTo(range.getBoundingClientRect());
          return;
        }
      }
      var first = root.querySelector('mark.hcs-hit');
      if (first) scrollTo(first.getBoundingClientRect());
    }, 30);
  }
  window.focusText = function (text) {
    pendingFocus = typeof text === 'string' ? text : '';
    if (window.__hcsDocxReady) applyFocus();
  };
  function fail(message) {
    statusEl.style.display = 'none';
    errorEl.style.display = 'block';
    errorEl.textContent = '暂时无法显示原版式：' + message + '。可切换到文字模式继续阅读。';
    window.__hcsDocxError = message;
  }
  function fitPages() {
    var wrapper = container.querySelector('.docx-wrapper');
    var page = wrapper ? wrapper.querySelector('section.docx') : null;
    if (!wrapper || !page) return;
    var pageWidth = page.getBoundingClientRect().width;
    if (!pageWidth) return;
    var scale = Math.min(1, (window.innerWidth - 16) / pageWidth);
    var fullHeight = wrapper.scrollHeight || wrapper.getBoundingClientRect().height;
    wrapper.style.transformOrigin = 'top center';
    wrapper.style.transform = 'scale(' + scale + ')';
    container.style.height = Math.ceil(fullHeight * scale + 28) + 'px';
    window.__hcsScale = scale;
  }
  function fitWhenImagesReady() {
    var images = Array.prototype.slice.call(document.images || []);
    Promise.all(images.map(function (img) {
      if (img.complete) return Promise.resolve();
      return new Promise(function (resolve) { img.onload = resolve; img.onerror = resolve; });
    })).then(function () { fitPages(); });
  }
  async function fetchDocument() {
    try {
      var response = await fetch('document.docx', { cache: 'no-store' });
      if (response.ok) return await response.arrayBuffer();
    } catch (_) { /* Fall back to the intercepted https URL below. */ }
    var fallback = await fetch('https://hcs.local/document.docx', { cache: 'no-store' });
    if (!fallback.ok) throw new Error('HTTP ' + fallback.status);
    return await fallback.arrayBuffer();
  }
  async function render() {
    try {
      if (!window.docx || !window.docx.renderAsync) throw new Error('renderer unavailable');
      var buffer = await fetchDocument();
      await window.docx.renderAsync(buffer, container, null, {
        className: 'docx',
        inWrapper: true,
        ignoreWidth: false,
        ignoreHeight: false,
        breakPages: true,
        renderHeaders: true,
        renderFooters: true,
        renderFootnotes: true,
        useBase64URL: true
      });
      statusEl.style.display = 'none';
      fitPages();
      setTimeout(fitPages, 120);
      setTimeout(fitWhenImagesReady, 260);
      window.__hcsDocxReady = true;
      setTimeout(function () { applyHighlights(); applyFocus(); }, 180);
    } catch (e) {
      fail((e && e.message) ? e.message : 'unknown error');
    }
  }
  window.addEventListener('resize', fitPages);
  render();
})();
