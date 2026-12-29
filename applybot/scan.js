// Read every visible question on the page. Runs inside the browser; returns plain data.
() => {
  const clean = t => (t || '').replace(/\s+/g, ' ').trim();
  const visible = el => {
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && s.display !== 'none' && r.right > 0 && r.bottom + scrollY > 0;
  };
  const text = el => {
    if (!el) return '';
    const copy = el.cloneNode(true);
    copy.querySelectorAll('input,select,textarea,button,svg,style,script,[role=listbox]').forEach(x => x.remove());
    return clean(copy.textContent);
  };
  const byIds = ids => clean((ids || '').split(/\s+/).map(i => text(document.getElementById(i))).join(' '));
  const own = el => byIds(el.getAttribute('aria-labelledby')) || text(el.labels && el.labels[0]) || clean(el.getAttribute('aria-label'));
  const BOX = '[data-field-path],.ashby-application-form-field-entry,fieldset,[role=group],[role=radiogroup],.application-question,.field-wrapper,.field';
  const title = box => {
    if (!box) return '';
    const heading = box.querySelector(':scope > legend') || box.querySelector('.ashby-application-form-question-title,.application-label,legend');
    if (heading) return text(heading);
    if (box.getAttribute('aria-labelledby')) return byIds(box.getAttribute('aria-labelledby'));
    const label = [...box.querySelectorAll('label')].find(l => !l.querySelector('input') && !(l.control && /radio|checkbox/.test(l.control.type)));
    return text(label) || clean(box.getAttribute('aria-label'));
  };
  // Ashby's education boxes carry a caption that is not tied to the control. Stop at the question itself.
  const caption = (el, box) => {
    for (let p = el.parentElement; p && p !== box; p = p.parentElement) {
      const label = [...p.querySelectorAll('label')].find(l => !l.querySelector('input') && (!l.control || l.control === el));
      if (label) return text(label);
    }
    return '';
  };
  // A month list and a year list side by side share one caption.
  const part = (label, options) => /\b(month|year)\b/i.test(label) ? '' :
    options.some(o => /^january$/i.test(o)) ? ' month' : options.length > 1 && options.every(o => /^\d{4}$/.test(o)) ? ' year' : '';
  const starred = t => /\*\s*$|✱\s*$|\(required\)\s*$/i.test(t);
  const strip = t => t.replace(/[\s*✱]+$/, '').replace(/\s*\(required\)$/i, '').trim();
  const markedRequired = box => !!box && [...box.querySelectorAll('label,legend')].some(l => /(^|[_\s-])required/i.test(l.className));

  document.querySelectorAll('[data-applybot]').forEach(el => el.removeAttribute('data-applybot'));
  const out = [], seen = new Set();
  let serial = 0;
  const tag = els => { serial++; els.forEach(el => el.setAttribute('data-applybot', String(serial))); return `[data-applybot="${serial}"]`; };
  // A question drawn as several boxes is tagged on each of them, in the order of its options.
  const push = (els, raw, kind, required, options = []) => {
    const label = strip(raw);
    // A question we cannot read must reach you, never slip through as an optional blank.
    if (!label) return push(els, '(question with no label, see the preview)', kind, kind !== 'file', options);
    // Sites print more under a question, and that can be the real question or the text you agree to.
    const near = [els].flat()[0].closest('[data-field-path],.ashby-application-form-field-entry,.field-wrapper,fieldset,.field');
    const help = text(near && near.querySelector('.ashby-application-form-question-description,.question-description'));
    out.push({label, help, kind, required: required || starred(raw), options, selector: tag([els].flat())});
  };

  const controls = [...document.querySelectorAll('input,select,textarea,[contenteditable=true]')].filter(el =>
    !['hidden', 'submit', 'button', 'image', 'reset', 'search'].includes(el.type) &&
    !/recaptcha|hcaptcha|turnstile/i.test(el.name + el.id + el.className) && !el.disabled &&
    el.getAttribute('aria-hidden') !== 'true');

  for (const el of controls) {
    if (seen.has(el) || el.closest('[class*=autofill-uploader],[class*=autofillPane]')) continue;
    const req = el.required || el.getAttribute('aria-required') === 'true';
    // Ashby wraps Yes/No buttons in an inner group with no title, so prefer the outer question box.
    const box = el.closest('[data-field-path]') || el.closest(BOX);

    if (el.type === 'file') { push(el, title(el.closest('[data-field-path],.file-upload,.field,.application-question,[role=group]')) || own(el), 'file', req || markedRequired(box)); continue; }

    // Yes / No drawn as two buttons over a hidden checkbox.
    if (el.type === 'checkbox' && box) {
      const buttons = [...box.querySelectorAll('button')].filter(b => /^(yes|no)$/i.test(clean(b.textContent)));
      if (buttons.length === 2) { seen.add(el); push(box, title(box), 'buttons', req || markedRequired(box), buttons.map(b => clean(b.textContent))); continue; }
    }
    if (el.type === 'radio' || el.type === 'checkbox') {
      // Greenhouse puts data consents straight into the form. Boxes there belong together only if they share a name.
      const near = box ? [...box.querySelectorAll(`input[type=${el.type}]`)] :
        controls.filter(c => c === el || (c.type === el.type && el.name && c.name === el.name));
      const group = el.type === 'radio' && el.name ? [...document.querySelectorAll(`input[type=radio][name="${CSS.escape(el.name)}"]`)] : near;
      const shown = group.some(g => visible(g) || (g.labels && g.labels[0] && visible(g.labels[0])));
      group.forEach(g => seen.add(g));
      if (!shown) continue;
      const names = group.map(g => own(g));
      if (el.type === 'checkbox' && group.length === 1) {
        const heading = title(box);
        // A lone tick box under a heading keeps the heading, so you can see what you agree to.
        push(el, heading && heading !== names[0] ? `${strip(heading)}: ${names[0]}` : names[0], 'checkbox', req || starred(heading) || markedRequired(box));
        continue;
      }
      // Ashby puts its text-message consent inside the phone question. Say what is being asked.
      const about = el.type === 'radio' && box && box.querySelector('[class*=consent-description] [class*=consentBody]');
      push(group, about ? `${strip(title(box))}: ${text(about).slice(0, 240)}` : title(box), el.type === 'radio' ? 'radio' : 'checkboxes', group.some(g => g.required || g.getAttribute('aria-required') === 'true') || markedRequired(box), names);
      continue;
    }
    if (!visible(el)) continue; // hidden trap fields are for bots; leave them alone
    const label = own(el) || caption(el, box) || title(box) || clean(el.placeholder);
    const must = req || markedRequired(box);
    if (el.tagName === 'SELECT') {
      const options = [...el.options].filter(o => o.value !== '' && !o.disabled).map(o => clean(o.textContent));
      push(el, strip(label) + part(label, options), 'select', must || starred(label), options);
    }
    else if (el.getAttribute('role') === 'combobox' || el.getAttribute('aria-autocomplete') === 'list') push(el, label, 'combobox', must);
    else push(el, label, el.tagName === 'TEXTAREA' || el.isContentEditable ? 'textarea' :
      el.type === 'date' || el.closest('.react-datepicker-wrapper,.ashby-application-form-input-date') ? 'date' : el.type === 'number' ? 'number' : 'text', must);
  }
  return out;
}
