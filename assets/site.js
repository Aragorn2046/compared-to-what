(() => {
  const plainClick = (event) => !event.defaultPrevented && event.button === 0 &&
    !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey;

  document.addEventListener('click', (event) => {
    const link = event.target.closest('a[data-youtube]');
    if (!link || !plainClick(event)) return;
    event.preventDefault();
    const frame = document.createElement('iframe');
    frame.src = `https://www.youtube-nocookie.com/embed/${encodeURIComponent(link.dataset.youtube)}?start=${encodeURIComponent(link.dataset.start)}&autoplay=1`;
    frame.title = link.getAttribute('aria-label') || 'YouTube video';
    frame.allow = 'accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share';
    frame.allowFullscreen = true;
    link.replaceWith(frame);
    frame.focus();
  });

  const makeButton = (text, className = 'button') => {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = className;
    button.textContent = text;
    return button;
  };
  const guessAnswers = document.querySelectorAll('.guess > .guess-controls + .guess-answer');
  const guessedValues = new Intl.NumberFormat('en-US', { maximumSignificantDigits: 16 });
  const logValues = new Intl.NumberFormat('en-US', { maximumSignificantDigits: 2 });
  const answerVisibility = 'onbeforematch' in document.documentElement ? 'until-found' : '';

  const fragmentTarget = (hash) => {
    try {
      return document.getElementById(decodeURIComponent(hash.slice(1).split(':~:')[0]));
    } catch (error) {
      if (!(error instanceof URIError)) throw error;
      return null;
    }
  };
  for (const answer of guessAnswers) {
    const controls = answer.previousElementSibling;
    const range = controls.querySelector('input');
    const output = controls.querySelector('output');
    const result = document.createElement('div');
    result.className = 'guess-result';
    result.tabIndex = -1;
    const guessed = document.createElement('p');
    const solution = document.createElement('p');
    guessed.id = `${range.id}-guessed`;
    solution.id = `${range.id}-solution`;
    result.setAttribute('role', 'group');
    result.setAttribute('aria-labelledby', `${guessed.id} ${solution.id}`);
    const valueText = document.createElement('span');
    valueText.className = 'stat-value';
    const display = controls.dataset.answer;
    valueText.textContent = display;
    solution.append('The answer is ', valueText, /[.!?]$/.test(display) ? '' : '.');
    const again = makeButton('Guess again', 'guess-again');
    result.append(guessed, solution, again);
    const log = controls.dataset.scale === 'log';
    const min = Number(controls.dataset.min);
    const max = Number(controls.dataset.max);
    const start = Number(controls.dataset.start);
    range.min = log ? Math.log10(min) : min;
    range.max = log ? Math.log10(max) : max;
    range.step = log ? 'any' : controls.dataset.step;
    const resetRange = () => {
      range.value = log ? Math.log10(start) : start;
    };
    resetRange();

    const showValue = () => {
      const position = range.valueAsNumber;
      const value = log ? Math.max(min, Math.min(max, 10 ** position)) : position;
      const text = log && value >= 1e6 ? `${logValues.format(value / 1e6)} million` :
        (log ? logValues : guessedValues).format(value);
      output.value = text + (text === '1' ? controls.dataset.suffixOne : controls.dataset.suffix);
      range.setAttribute('aria-valuetext', output.value);
    };
    const close = () => {
      controls.hidden = false;
      answer.setAttribute('hidden', answerVisibility);
    };
    const open = () => {
      answer.hidden = false;
      controls.hidden = true;
    };
    range.addEventListener('input', showValue);
    controls.querySelector('button').addEventListener('click', () => {
      guessed.textContent = `You guessed ${output.value}.`;
      answer.prepend(result);
      open();
      result.focus();
    });
    again.addEventListener('click', () => {
      resetRange();
      showValue();
      result.remove();
      close();
      range.focus();
    });
    answer.addEventListener('beforematch', open);
    showValue();
    if (answer.contains(fragmentTarget(location.hash))) open();
    else close();
  }

  const revealFragment = (hash) => {
    const target = fragmentTarget(hash);
    const answer = target?.closest('.guess > .guess-controls + .guess-answer[hidden]');
    if (answer) {
      answer.hidden = false;
      answer.previousElementSibling.hidden = true;
      return target;
    }
  };
  window.addEventListener('hashchange', () => revealFragment(location.hash)?.scrollIntoView());
  document.addEventListener('click', (event) => {
    const link = event.target.closest('a[href]');
    if (!link || !plainClick(event) || !link.hash || link.target) return;
    if (link.origin === location.origin && link.pathname === location.pathname && link.search === location.search) {
      revealFragment(link.hash);
    }
  });

  const panel = document.createElement('div');
  if (typeof panel.showPopover === 'function') {
    panel.className = 'source-panel';
    panel.setAttribute('popover', 'auto');
    panel.setAttribute('role', 'dialog');
    panel.setAttribute('aria-label', 'Source evidence');
    document.body.append(panel);
    let invoker;
    let openOnPointerDown;
    const place = () => {
      if (!invoker || !panel.matches(':popover-open')) return;
      const chip = invoker.getBoundingClientRect();
      const width = document.documentElement.clientWidth;
      const height = document.documentElement.clientHeight;
      const below = chip.bottom + 8;
      const above = chip.top - panel.offsetHeight - 8;
      panel.style.setProperty('--source-left', `${Math.max(8, Math.min(chip.left, width - panel.offsetWidth - 8))}px`);
      panel.style.setProperty('--source-top', `${Math.max(8, Math.min(below + panel.offsetHeight <= height - 8 ? below : above,
        height - panel.offsetHeight - 8))}px`);
    };
    panel.addEventListener('toggle', () => {
      if (panel.matches(':popover-open') || !invoker) return;
      if (panel.contains(document.activeElement) || document.activeElement === document.body) {
        invoker.focus({ preventScroll: true });
      }
      invoker = null;
    });
    panel.addEventListener('focusout', (event) => {
      if (!event.relatedTarget || panel.contains(event.relatedTarget) || !panel.matches(':popover-open')) return;
      invoker = null;
      panel.hidePopover();
    });
    window.addEventListener('resize', place);
    window.addEventListener('scroll', place, { passive: true });
    document.addEventListener('pointerdown', (event) => {
      const chip = event.target.closest('a.source-chip');
      openOnPointerDown = plainClick(event) && chip === invoker && panel.matches(':popover-open') ? chip : null;
    });
    document.addEventListener('click', (event) => {
      const chip = event.target.closest('a.source-chip');
      const wasOpen = event.detail > 0 && chip && chip === openOnPointerDown;
      openOnPointerDown = null;
      if (!chip || !plainClick(event)) return;
      if (wasOpen || (invoker === chip && panel.matches(':popover-open'))) {
        event.preventDefault();
        if (panel.matches(':popover-open')) panel.hidePopover();
        return;
      }
      const source = fragmentTarget(chip.hash);
      const keys = [chip.dataset.fact, ...(chip.dataset.relatedFacts?.split(' ') ?? [])];
      const facts = keys.map((key) =>
        source?.querySelector(`.source-facts > li[data-fact="${CSS.escape(key)}"]`)).filter(Boolean);
      const title = source?.querySelector('[data-proof="source-title"]')?.closest('a');
      if (!facts.length || !title) return;
      event.preventDefault();
      const heading = document.createElement('p');
      const titleLink = title.cloneNode(true);
      const date = source.querySelector('[data-proof="publication-date"]');
      heading.append(titleLink, ' · ', date.textContent);
      panel.replaceChildren(heading);
      for (const fact of facts) {
        const group = document.createElement('div');
        for (const field of fact.querySelectorAll('[data-proof="scope"], [data-proof="evidence"], [data-proof="locator"], [data-proof="note"]')) {
          const paragraph = document.createElement('p');
          paragraph.textContent = field.textContent;
          group.append(paragraph);
        }
        panel.append(group);
      }
      const sourceListLink = document.createElement('a');
      sourceListLink.href = chip.hash;
      sourceListLink.textContent = 'See it in the source list';
      sourceListLink.addEventListener('click', (event) => {
        if (!plainClick(event)) return;
        invoker = null;
        panel.hidePopover();
        source.tabIndex = -1;
        source.focus({ preventScroll: true });
      });
      panel.append(sourceListLink);
      invoker = chip;
      if (!panel.matches(':popover-open')) panel.showPopover();
      panel.scrollTop = 0;
      place();
      titleLink.focus({ preventScroll: true });
    });
  }

  const dealActions = document.querySelector('.page-deal .deal-actions');
  if (dealActions) {
    const printButton = makeButton('Print this sheet');
    printButton.addEventListener('click', () => window.print());
    dealActions.prepend(printButton);
  }

  let printState;
  window.addEventListener('beforeprint', () => {
    if (printState) return;
    const details = Array.from(document.querySelectorAll('details'), (detail) =>
      [detail, detail.open, detail.getAttribute('name')]);
    const answers = Array.from(guessAnswers, (answer) => [answer, answer.getAttribute('hidden')]);
    printState = { details, answers };
    for (const [detail] of details) detail.removeAttribute('name');
    for (const [detail] of details) detail.open = true;
    for (const [answer] of answers) answer.hidden = false;
  });
  window.addEventListener('afterprint', () => {
    if (!printState) return;
    for (const [detail, open, name] of printState.details) {
      detail.open = open;
      if (name !== null) detail.setAttribute('name', name);
    }
    for (const [answer, hidden] of printState.answers) {
      if (hidden !== null) answer.setAttribute('hidden', hidden);
    }
    printState = null;
  });
})();
