(() => {
  document.addEventListener('click', (event) => {
    const link = event.target.closest('a[data-youtube]');
    if (!link || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    const frame = document.createElement('iframe');
    frame.src = `https://www.youtube-nocookie.com/embed/${encodeURIComponent(link.dataset.youtube)}?start=${encodeURIComponent(link.dataset.start)}&autoplay=1`;
    frame.title = link.getAttribute('aria-label') || 'YouTube video';
    frame.allow = 'accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share';
    frame.allowFullscreen = true;
    link.replaceWith(frame);
    frame.focus();
  });

  let openedForPrint = [];
  window.addEventListener('beforeprint', () => {
    openedForPrint = Array.from(document.querySelectorAll('.sources details:not([open])'));
    openedForPrint.forEach((detail) => { detail.open = true; });
  });
  window.addEventListener('afterprint', () => {
    openedForPrint.forEach((detail) => { detail.open = false; });
    openedForPrint = [];
  });
})();
