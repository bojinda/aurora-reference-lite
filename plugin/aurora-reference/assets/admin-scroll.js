/* Restore the operator's position after navigation within a plugin administration screen. */
(() => {
  if (document.querySelector('[data-document-workflow]')) return;
  const here = new URL(location.href);
  const page = here.searchParams.get('page');
  const tab = here.searchParams.get('tab') || 'overview';
  const key = 'tcrc-scroll:' + here.pathname + ':' + page + ':' + tab;
  let navigating = false;
  const sameScreen = url => url.origin === here.origin && url.pathname === here.pathname &&
    url.searchParams.get('page') === page && (url.searchParams.get('tab') || 'overview') === tab;
  document.addEventListener('click', event => {
    const a = event.target.closest('a[href]');
    if (a && !event.ctrlKey && !event.metaKey && !event.shiftKey && !a.target)
      navigating = sameScreen(new URL(a.href)) && !a.hash;
  });
  document.addEventListener('submit', event => {
    const target = new URL(event.target.getAttribute('action') || here.href, here);
    navigating = target.origin === here.origin && !target.hash &&
      (target.pathname === here.pathname || target.pathname.endsWith('/admin-post.php'));
  });
  window.addEventListener('pagehide', () => {
    if (navigating) {
      try { sessionStorage.setItem(key, JSON.stringify([Date.now(), scrollY])); } catch {}
    }
    navigating = false;
  });
  window.addEventListener('pageshow', event => {
    try {
      const saved = JSON.parse(sessionStorage.getItem(key));
      sessionStorage.removeItem(key);
      if (saved && !event.persisted && !location.hash && Date.now() - saved[0] < 60000)
        requestAnimationFrame(() => scrollTo(0, saved[1]));
    } catch {}
  });
})();
