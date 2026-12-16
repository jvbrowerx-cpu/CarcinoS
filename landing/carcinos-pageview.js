/*
 * CarcinoS site traffic counting (everyone, signed in or not)
 *
 * Records one anonymous page view per page load: which page, where the visit
 * came from (the weekly email, LinkedIn, Google, a partner link, or direct),
 * a random visitor id kept in this browser (not linked to any account), and
 * whether the viewer is signed in (yes/no only — no name, no email).
 *
 * Bots and link scanners are skipped, and so are the admin pages.
 *
 * Self-contained: it does not touch the page, its login, its Supabase client
 * or any other script. If anything goes wrong it silently does nothing and the
 * page works exactly as before. Removing the <script> line that loads it
 * switches it off.
 */
(function () {
  'use strict';
  try {
    var SUPABASE_URL = 'https://kbsingwzbgbdkmhmdaep.supabase.co';
    var SUPABASE_ANON_KEY = 'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6Imtic2luZ3d6YmdiZGttaG1kYWVwIiwicm9sZSI6ImFub24iLCJpYXQiOjE3ODA1NzcyMTIsImV4cCI6MjA5NjE1MzIxMn0.NgC1xqY22-q4dLOhsuBb10uPHcnkEP8smSTtcwUqMpY';
    var VISITOR_KEY = 'carcinos-visitor-v1';
    var VISIT_KEY = 'carcinos-visit-v1';      // where the current visit came from
    var VISIT_GAP_MS = 30 * 60 * 1000;        // 30 minutes of quiet ends a visit
    var AUTH_KEY = 'carcinos-auth';

    var path = window.location.pathname || '/';
    if (path.indexOf('/admin') === 0) return;
    if (window.location.hostname === 'localhost') return;

    var ua = navigator.userAgent || '';
    if (navigator.webdriver ||
        /bot|crawl|spider|slurp|headless|preview|scanner|facebookexternalhit|embedly|lighthouse|pingdom|monitor/i.test(ua)) return;

    function clean(v, max) {
      return String(v || '').toLowerCase().replace(/[^a-z0-9_.-]+/g, '').slice(0, max || 64);
    }
    function store(k, v) { try { window.localStorage.setItem(k, JSON.stringify(v)); } catch (e) {} }
    function read(k) { try { return JSON.parse(window.localStorage.getItem(k) || 'null'); } catch (e) { return null; } }

    function visitorId() {
      var id = read(VISITOR_KEY);
      if (typeof id === 'string' && /^[a-z0-9]{8,40}$/.test(id)) return id;
      id = (Date.now().toString(36) + Math.random().toString(36).slice(2, 12)).slice(0, 24);
      store(VISITOR_KEY, id);
      return id;
    }

    // Where did this visit come from? A tagged link wins; otherwise the referring
    // site; otherwise "direct". Webmail referrers count as the email.
    function sourceNow() {
      var q = new URLSearchParams(window.location.search);
      var s = clean(q.get('utm_source'));
      if (s) return { source: s, medium: clean(q.get('utm_medium')), campaign: clean(q.get('utm_campaign'), 120) };
      if (q.get('c') && path.indexOf('/s') === 0) return { source: 'share', medium: 'card', campaign: '' };
      try {
        if (document.referrer) {
          var host = new URL(document.referrer).hostname.replace(/^www\./, '');
          if (host && host !== window.location.hostname.replace(/^www\./, '')) {
            var known = [
              [/mail\.google\.com$|outlook\.(live|office|office365)\.com$|mail\.yahoo\.com$|mail\.aol\.com$|icloud\.com$/, 'email'],
              [/(^|\.)t\.co$|twitter\.com$|(^|\.)x\.com$/, 'twitter'],
              [/linkedin\.com$|lnkd\.in$/, 'linkedin'],
              [/instagram\.com$/, 'instagram'],
              [/facebook\.com$|fb\.com$/, 'facebook'],
              [/(^|\.)google\./, 'google'],
              [/bing\.com$/, 'bing'],
              [/duckduckgo\.com$/, 'duckduckgo'],
              [/studentdoctor\.net$/, 'sdn']
            ];
            for (var i = 0; i < known.length; i++) {
              if (known[i][0].test(host)) return { source: known[i][1], medium: '', campaign: '' };
            }
            return { source: clean(host), medium: 'referral', campaign: '' };
          }
        }
      } catch (e) {}
      return null;   // nothing new: keep the current visit's source
    }

    function signedIn() {
      try {
        var s = read(AUTH_KEY);
        if (s && s.currentSession) s = s.currentSession;
        return !!(s && s.access_token && s.user && s.user.id);
      } catch (e) { return false; }
    }

    var now = Date.now();
    var visit = read(VISIT_KEY);
    var fresh = sourceNow();
    if (fresh) {
      visit = { source: fresh.source, medium: fresh.medium, campaign: fresh.campaign, last: now };
    } else if (!visit || !visit.last || now - visit.last > VISIT_GAP_MS) {
      visit = { source: 'direct', medium: '', campaign: '', last: now };
    } else {
      visit.last = now;
    }
    store(VISIT_KEY, visit);

    // Wait a moment so the page's own login code has restored the session.
    window.setTimeout(function () {
      try {
        fetch(SUPABASE_URL + '/rest/v1/rpc/record_page_view', {
          method: 'POST',
          keepalive: true,
          headers: {
            'apikey': SUPABASE_ANON_KEY,
            'Authorization': 'Bearer ' + SUPABASE_ANON_KEY,
            'Content-Type': 'application/json'
          },
          body: JSON.stringify({
            p_path: path.slice(0, 200),
            p_source: visit.source,
            p_medium: visit.medium || null,
            p_campaign: visit.campaign || null,
            p_visitor: visitorId(),
            p_member: signedIn()
          })
        }).catch(function () {});
      } catch (e) {}
    }, 1500);
  } catch (e) {}
})();
