(() => {

  const tabsOf = (list) => [...list.querySelectorAll('[role="tab"]')];

  function select(list, tab) {
    const section = list.parentElement;
    for (const t of tabsOf(list)) {
      const on = t === tab;
      t.setAttribute("aria-selected", on);
      t.tabIndex = on ? 0 : -1;
      const panel = section.querySelector(`#${CSS.escape(t.getAttribute("aria-controls"))}`);
      if (panel) panel.hidden = !on;
    }
  }

  document.addEventListener("click", (event) => {
    const tab = event.target.closest('.rtabs [role="tab"]');
    if (tab) {
      select(tab.parentElement, tab);
    }
  });

  document.addEventListener("keydown", (event) => {
    const tab = event.target.closest && event.target.closest('.rtabs [role="tab"]');
    if (!tab || event.metaKey || event.ctrlKey || event.altKey) return;
    const tabs = tabsOf(tab.parentElement);
    const i = tabs.indexOf(tab);
    const to = { ArrowLeft: i - 1, ArrowRight: i + 1, Home: 0, End: tabs.length - 1 }[event.key];
    if (to === undefined) return;
    event.preventDefault();
    const next = tabs[(to + tabs.length) % tabs.length];
    select(tab.parentElement, next);
    next.focus();
  });
})();
