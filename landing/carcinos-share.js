/*
 * CarcinoS: share a card from the website (This Week and Archive).
 *
 * Same message as the Share buttons in the weekly email:
 *   - on a phone: the phone's own share sheet (Messages, Mail, WhatsApp...)
 *   - on a computer: a small menu with Text, Email and Copy link
 * The link is carcino-s.com/s/?c=<card id>, which chat apps show as the
 * CarcinoS picture card, so any published card can be shared, including ones
 * the reader did not receive by email.
 *
 * Nothing is sent until the reader presses send in their own app. Shares are
 * counted anonymously (no names, no message text). Self-contained: if anything
 * fails, the rest of the page is unaffected.
 *
 * Usage in a card template:
 *   <button class="cs-share-btn" data-share-id="<id>" data-share-title="<title>"
 *           data-share-sowhat="<so what>" data-share-paper="<paper url>">Share</button>
 */
(function () {
  'use strict';
  var SB = 'https://kbsingwzbgbdkmhmdaep.supabase.co';
  var KEY = 'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6Imtic2luZ3d6YmdiZGttaG1kYWVwIiwicm9sZSI6ImFub24iLCJpYXQiOjE3ODA1NzcyMTIsImV4cCI6MjA5NjE1MzIxMn0.NgC1xqY22-q4dLOhsuBb10uPHcnkEP8smSTtcwUqMpY';
  var INVITE = 'https://carcino-s.com/invite/';

  function plain(s) {
    var d = document.createElement('div'); d.innerHTML = String(s || '');
    return (d.textContent || '').replace(/\s+/g, ' ').trim();
  }
  function count(medium) {
    try {
      fetch(SB + '/rest/v1/rpc/record_link_open', {
        method: 'POST', keepalive: true,
        headers: { apikey: KEY, Authorization: 'Bearer ' + KEY, 'Content-Type': 'application/json' },
        body: JSON.stringify({ p_source: 'share', p_medium: medium, p_page: location.pathname.slice(0, 200) })
      }).catch(function () {});
    } catch (e) {}
  }
  var isPhone = /iPhone|iPad|iPod|Android/i.test(navigator.userAgent) ||
                (navigator.maxTouchPoints > 1 && /Macintosh/.test(navigator.userAgent));

  // ── styles (scoped by class names) ──
  var css = document.createElement('style');
  css.textContent =
    '.cs-share-btn{display:inline-flex;align-items:center;gap:5px;background:none;border:0;padding:0;cursor:pointer;' +
      'font:600 12px/1 inherit;font-family:inherit;color:inherit;opacity:.85}' +
    '.cs-share-btn:hover{opacity:1;text-decoration:underline}' +
    '.cs-share-btn svg{width:14px;height:14px;flex-shrink:0}' +
    '.cs-share-menu{position:absolute;z-index:9999;min-width:210px;background:#0b120e;border:1px solid #79ad86;border-radius:8px;' +
      'box-shadow:0 8px 24px rgba(0,0,0,.45);padding:6px;font-family:Inter,system-ui,sans-serif}' +
    '.cs-share-menu button,.cs-share-menu a{display:block;width:100%;text-align:left;background:none;border:0;border-radius:6px;' +
      'padding:9px 12px;color:#e6e8e6;font-size:14px;font-weight:500;text-decoration:none;cursor:pointer;font-family:inherit}' +
    '.cs-share-menu button:hover,.cs-share-menu a:hover{background:rgba(114,176,127,.15);color:#fff}' +
    '.cs-share-menu .cs-note{color:#728075;font-size:11.5px;padding:6px 12px 4px;line-height:1.4}' +
    '.cs-share-ok{color:#72b07f !important}';
  document.head.appendChild(css);

  var menu = null;
  function closeMenu() { if (menu) { menu.remove(); menu = null; } }
  document.addEventListener('click', function (e) {
    if (menu && !menu.contains(e.target) && !e.target.closest('.cs-share-btn')) closeMenu();
  });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape') closeMenu(); });
  window.addEventListener('scroll', closeMenu, { passive: true });

  function share(btn) {
    var id = String(btn.getAttribute('data-share-id') || '').toLowerCase();
    if (!/^[0-9a-f-]{36}$/.test(id)) return;
    var title = plain(btn.getAttribute('data-share-title')) || 'An oncology paper';
    var soWhat = plain(btn.getAttribute('data-share-sowhat')).replace(/^so what[^:]*:\s*/i, '');
    var paper = String(btn.getAttribute('data-share-paper') || '');
    if (!/^https:\/\//i.test(paper)) paper = '';
    var link = 'https://carcino-s.com/s/?c=' + id;
    var line = 'Worth a look on CarcinoS';
    var shortTitle = title.length <= 110 ? title : title.slice(0, 107).replace(/\s+\S*$/, '') + '...';

    // Phones: the phone's own share sheet does everything (Messages, Mail, ...).
    if (isPhone && navigator.share) {
      count('web_native');
      navigator.share({ text: line, url: link }).catch(function () {});
      return;
    }

    // Computers: small menu.
    closeMenu();
    var body = ["Thought you'd want to see this one:", title];
    if (soWhat) body.push(soWhat);
    if (paper) body.push('Paper: ' + paper);
    body.push('On CarcinoS: ' + link);
    body.push('Shared from CarcinoS, physician-reviewed oncology updates: ' + INVITE + '?utm_source=share&utm_medium=email');
    var mailto = 'mailto:?subject=' + encodeURIComponent('Worth a look: ' + shortTitle) +
                 '&body=' + encodeURIComponent(body.join('\n\n'));
    var textPage = '/share/?c=' + id + '&t=' + encodeURIComponent(shortTitle);

    menu = document.createElement('div');
    menu.className = 'cs-share-menu';
    menu.setAttribute('role', 'menu');
    menu.innerHTML =
      '<a role="menuitem" data-m="web_email">&#9993;&nbsp; Email a colleague</a>' +
      '<a role="menuitem" data-m="web_text" target="_blank" rel="noopener">&#128172;&nbsp; Text a colleague</a>' +
      '<button type="button" role="menuitem" data-m="web_copy">&#128279;&nbsp; Copy link</button>' +
      '<div class="cs-note">Nothing is sent until you press send.</div>';
    menu.querySelector('[data-m="web_email"]').href = mailto;
    menu.querySelector('[data-m="web_text"]').href = textPage;
    menu.addEventListener('click', function (e) {
      var item = e.target.closest('[data-m]');
      if (!item) return;
      var m = item.getAttribute('data-m');
      if (m !== 'web_text') count(m);   // the Text page counts itself
      if (m === 'web_copy') {
        e.preventDefault();
        var done = function () { item.textContent = 'Link copied'; item.classList.add('cs-share-ok'); setTimeout(closeMenu, 1200); };
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(link).then(done, function () { window.prompt('Copy this link:', link); closeMenu(); });
        } else { window.prompt('Copy this link:', link); closeMenu(); }
        return;
      }
      setTimeout(closeMenu, 50);
    });
    document.body.appendChild(menu);
    var r = btn.getBoundingClientRect();
    var left = Math.min(window.scrollX + r.left, window.scrollX + document.documentElement.clientWidth - menu.offsetWidth - 12);
    var top = window.scrollY + r.bottom + 6;
    if (r.bottom + menu.offsetHeight + 12 > window.innerHeight) top = window.scrollY + r.top - menu.offsetHeight - 6;
    menu.style.left = Math.max(window.scrollX + 8, left) + 'px';
    menu.style.top = top + 'px';
  }

  document.addEventListener('click', function (e) {
    var btn = e.target.closest && e.target.closest('.cs-share-btn');
    if (!btn) return;
    e.preventDefault();
    try { share(btn); } catch (err) {}
  });

  // Icon used by the pages' button markup.
  window.CS_SHARE_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 12v7a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-7"/><path d="M16 6l-4-4-4 4"/><path d="M12 2v13"/></svg>';
})();
