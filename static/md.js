'use strict';
// Markdown -> DOM nodes for the plan view and the chat: headings, lists, tables, quotes, code, bold, links. Text only ever becomes text nodes.
window.mdNodes = (() => {
  const mk = (tag, ...kids) => { const n = document.createElement(tag); n.append(...kids); return n; };
  function inline(s) {
    const out = [], re = /`([^`]+)`|\*\*(.+?)\*\*|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s)>\]]+)/g;
    let at = 0, m;
    while ((m = re.exec(s))) {
      if (m.index > at) out.push(s.slice(at, m.index));
      if (m[1] != null) out.push(mk('code', m[1]));
      else if (m[2] != null) out.push(mk('b', ...inline(m[2])));
      else { const a = mk('a', m[3] || m[5]); a.href = m[4] || m[5]; a.target = '_blank'; a.rel = 'noopener noreferrer'; out.push(a); }
      at = re.lastIndex;
    }
    if (at < s.length) out.push(s.slice(at));
    return out;
  }
  const cells = (l) => l.trim().replace(/^\||\|$/g, '').split(/(?<!\\)\|/).map((x) => x.trim().replace(/\\\|/g, '|'));
  const ITEM = /^(\s*)([-*]|\d+[.)])\s+(.*)$/;
  const isRow = (l) => /^\s*\|.*\|\s*$/.test(l || ''), isRule = (l) => /^\s*\|[\s:|-]+\|\s*$/.test(l || '');
  const QUOTE = /^\s*>\s?/;
  function render(text) {
    const L = String(text).replace(/\r/g, '').split('\n'), out = [];
    let i = 0;
    while (i < L.length) {
      const l = L[i];
      let m;
      if (!l.trim()) { i++; continue; }
      if (/^\s*```/.test(l)) {
        const b = [];
        for (i++; i < L.length && !/^\s*```/.test(L[i]); i++) b.push(L[i]);
        i++; out.push(mk('pre', b.join('\n'))); continue;
      }
      if ((m = /^(#{1,6})\s+(.*)$/.exec(l))) { out.push(mk('h' + Math.min(6, m[1].length + 1), ...inline(m[2]))); i++; continue; }
      if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(l)) { out.push(mk('hr')); i++; continue; }
      if (QUOTE.test(l)) {
        const b = [];
        for (; i < L.length && QUOTE.test(L[i]); i++) b.push(L[i].replace(QUOTE, ''));
        out.push(mk('blockquote', ...render(b.join('\n')))); continue;
      }
      if (isRow(l) && isRule(L[i + 1])) {
        const head = mk('tr', ...cells(l).map((x) => mk('th', ...inline(x)))), body = mk('tbody');
        for (i += 2; isRow(L[i]); i++) body.append(mk('tr', ...cells(L[i]).map((x) => mk('td', ...inline(x)))));
        const w = mk('div', mk('table', mk('thead', head), body)); w.className = 'tbl'; out.push(w); continue;
      }
      if (ITEM.test(l)) {
        const root = mk('div'), stack = []; // [indent, list, last item]
        for (; i < L.length; i++) {
          m = ITEM.exec(L[i]);
          if (!m) {
            if (!L[i].trim()) { if (ITEM.test(L[i + 1] || '') || /^\s{2,}\S/.test(L[i + 1] || '')) continue; break; }
            if (!/^\s/.test(L[i])) break;
            stack[stack.length - 1][2].append(mk('br'), ...inline(L[i].trim())); continue; // continuation line
          }
          const ind = m[1].length, ol = /\d/.test(m[2]);
          while (stack.length > 1 && ind < stack[stack.length - 1][0]) stack.pop();
          let top = stack[stack.length - 1];
          if (!top || ind > top[0] + 1) {
            const list = mk(ol ? 'ol' : 'ul');
            if (ol) list.start = parseInt(m[2], 10);
            (top ? top[2] : root).append(list);
            stack.push(top = [ind, list, null]);
          }
          top[2] = mk('li', ...inline(m[3])); top[1].append(top[2]);
        }
        out.push(...root.childNodes); continue;
      }
      const p = [];
      for (; i < L.length && L[i].trim() && !/^\s*```|^#{1,6}\s/.test(L[i]) && !ITEM.test(L[i]) && !QUOTE.test(L[i]) && !(isRow(L[i]) && isRule(L[i + 1])); i++) {
        if (p.length) p.push(mk('br'));
        p.push(...inline(L[i].trim()));
      }
      out.push(mk('p', ...p));
    }
    return out;
  }
  return render;
})();
