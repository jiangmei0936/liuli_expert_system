// 离线零依赖 XSS-safe Markdown 渲染器（支持标题、列表、引用、代码块、GFM 表格、行内样式与链接）
(function () {
  function escHtml(text) {
    return String(text ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function safeUrl(raw) {
    const trimmed = String(raw || "").trim();
    if (/^https?:\/\/[^\s"'<>]+$/i.test(trimmed)) return trimmed;
    return "";
  }

  function renderInline(raw) {
    let text = escHtml(raw);
    const codeTokens = [];
    text = text.replace(/`([^`\n]+)`/g, function (_m, inner) {
      const id = codeTokens.length;
      codeTokens.push("<code>" + inner + "</code>");
      return "\u0000CODE" + id + "\u0000";
    });

    text = text.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, function (_m, label, url) {
      const clean = safeUrl(url);
      if (!clean) return label;
      return (
        '<a href="' +
        escHtml(clean) +
        '" target="_blank" rel="noopener noreferrer">' +
        label +
        "</a>"
      );
    });

    text = text.replace(/\*\*([^*\n]+?)\*\*/g, "<strong>$1</strong>");
    text = text.replace(/__([^_\n]+?)__/g, "<strong>$1</strong>");
    text = text.replace(/~~([^~\n]+?)~~/g, "<del>$1</del>");
    text = text.replace(/(^|[^*])\*([^*\n]+?)\*(?!\*)/g, "$1<em>$2</em>");
    text = text.replace(/(^|[^_\w])_([^_\n]+?)_(?![_\w])/g, "$1<em>$2</em>");

    text = text.replace(/\u0000CODE(\d+)\u0000/g, function (_m, idx) {
      return codeTokens[Number(idx)] || "";
    });
    return text;
  }

  function splitTableCells(line) {
    let trimmed = line.trim();
    if (trimmed.startsWith("|")) trimmed = trimmed.slice(1);
    if (trimmed.endsWith("|")) trimmed = trimmed.slice(0, -1);
    return trimmed.split("|").map(function (c) {
      return c.trim();
    });
  }

  function isTableSeparator(line) {
    const cells = splitTableCells(line);
    if (!cells.length) return false;
    return cells.every(function (c) {
      return /^:?-{3,}:?$/.test(c);
    });
  }

  function tableAlign(sepCell) {
    const left = sepCell.startsWith(":");
    const right = sepCell.endsWith(":");
    if (left && right) return "center";
    if (right) return "right";
    return "left";
  }

  function renderMarkdown(source) {
    const normalized = String(source || "").replace(/\r\n?/g, "\n").trim();
    if (!normalized) return '<p class="md-empty">（空内容）</p>';

    const fences = [];
    const withFenceTokens = normalized.replace(
      /```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g,
      function (_m, lang, code) {
        const idx = fences.length;
        const langClass = lang ? ' class="lang-' + escHtml(lang) + '"' : "";
        fences.push(
          '<pre class="md-pre"><code' + langClass + ">" + escHtml(code.replace(/\n$/, "")) + "</code></pre>"
        );
        return "\n\u0000FENCE" + idx + "\u0000\n";
      }
    );

    const lines = withFenceTokens.split("\n");
    const out = [];
    let i = 0;

    while (i < lines.length) {
      const line = lines[i];
      const trimmed = line.trim();

      if (!trimmed) {
        i += 1;
        continue;
      }

      const fenceMatch = /^\u0000FENCE(\d+)\u0000$/.exec(trimmed);
      if (fenceMatch) {
        out.push(fences[Number(fenceMatch[1])] || "");
        i += 1;
        continue;
      }

      if (/^(?:-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
        out.push("<hr>");
        i += 1;
        continue;
      }

      const heading = /^(#{1,6})\s+(.+?)\s*#*$/.exec(trimmed);
      if (heading) {
        const level = heading[1].length;
        out.push("<h" + level + ">" + renderInline(heading[2]) + "</h" + level + ">");
        i += 1;
        continue;
      }

      // GFM 表格
      if (
        trimmed.includes("|") &&
        i + 1 < lines.length &&
        lines[i + 1].includes("|") &&
        isTableSeparator(lines[i + 1])
      ) {
        const headers = splitTableCells(line);
        const aligns = splitTableCells(lines[i + 1]).map(tableAlign);
        i += 2;
        const bodyRows = [];
        while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
          bodyRows.push(splitTableCells(lines[i]));
          i += 1;
        }
        let html = '<div class="md-table-wrap"><table class="md-table"><thead><tr>';
        headers.forEach(function (cell, colIdx) {
          const align = aligns[colIdx] || "left";
          html += '<th style="text-align:' + align + '">' + renderInline(cell) + "</th>";
        });
        html += "</tr></thead><tbody>";
        bodyRows.forEach(function (row) {
          html += "<tr>";
          for (let c = 0; c < headers.length; c += 1) {
            const align = aligns[c] || "left";
            html += '<td style="text-align:' + align + '">' + renderInline(row[c] || "") + "</td>";
          }
          html += "</tr>";
        });
        html += "</tbody></table></div>";
        out.push(html);
        continue;
      }

      // 引用块
      if (/^>\s?/.test(trimmed)) {
        const quoteLines = [];
        while (i < lines.length && /^>\s?/.test(lines[i].trim())) {
          quoteLines.push(lines[i].trim().replace(/^>\s?/, ""));
          i += 1;
        }
        out.push("<blockquote>" + renderMarkdown(quoteLines.join("\n")) + "</blockquote>");
        continue;
      }

      // 无序 / 有序列表
      const ulMatch = /^(\s*)[-*+]\s+(.+)$/.exec(line);
      const olMatch = /^(\s*)\d+[.)]\s+(.+)$/.exec(line);
      if (ulMatch || olMatch) {
        const isOrdered = Boolean(olMatch);
        const tag = isOrdered ? "ol" : "ul";
        const itemRe = isOrdered ? /^(\s*)\d+[.)]\s+(.+)$/ : /^(\s*)[-*+]\s+(.+)$/;
        const items = [];
        while (i < lines.length) {
          const m = itemRe.exec(lines[i]);
          if (!m) break;
          items.push({ indent: m[1].length, text: m[2] });
          i += 1;
        }
        let html = "<" + tag + ">";
        let nestedOpen = false;
        items.forEach(function (item, idx) {
          const prevIndent = idx > 0 ? items[idx - 1].indent : item.indent;
          if (idx > 0 && item.indent > prevIndent + 1 && !nestedOpen) {
            html = html.replace(/<\/li>$/, "") + "<" + tag + ">";
            nestedOpen = true;
          } else if (nestedOpen && item.indent <= items[0].indent) {
            html += "</" + tag + "></li>";
            nestedOpen = false;
          }
          html += "<li>" + renderInline(item.text) + "</li>";
        });
        if (nestedOpen) html += "</" + tag + "></li>";
        html += "</" + tag + ">";
        out.push(html);
        continue;
      }

      // 普通段落
      const para = [];
      while (i < lines.length) {
        const cur = lines[i];
        const ct = cur.trim();
        if (
          !ct ||
          /^\u0000FENCE(\d+)\u0000$/.test(ct) ||
          /^(#{1,6})\s+/.test(ct) ||
          /^(?:-{3,}|\*{3,}|_{3,})$/.test(ct) ||
          /^>\s?/.test(ct) ||
          /^(\s*)[-*+]\s+/.test(cur) ||
          /^(\s*)\d+[.)]\s+/.test(cur) ||
          (ct.includes("|") && i + 1 < lines.length && lines[i + 1].includes("|") && isTableSeparator(lines[i + 1]))
        ) {
          break;
        }
        para.push(renderInline(ct));
        i += 1;
      }
      if (para.length) {
        out.push("<p>" + para.join("<br>") + "</p>");
      } else {
        out.push("<p>" + renderInline(trimmed) + "</p>");
        i += 1;
      }
    }

    return out.join("\n");
  }

  window.renderMarkdown = renderMarkdown;
})();
