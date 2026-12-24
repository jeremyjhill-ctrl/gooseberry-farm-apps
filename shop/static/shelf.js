// The Shelf pages (shop/shelf.py).
(function () {
  // A photo is shrunk on the phone before it's sent: a picture for the fabric's page, and a small one for lists.
  function shrink(img, max, q) {
    var k = Math.min(1, max / Math.max(img.naturalWidth, img.naturalHeight));
    var c = document.createElement('canvas');
    c.width = Math.max(1, Math.round(img.naturalWidth * k)); c.height = Math.max(1, Math.round(img.naturalHeight * k));
    var x = c.getContext('2d');
    x.fillStyle = '#fff'; x.fillRect(0, 0, c.width, c.height);
    x.drawImage(img, 0, 0, c.width, c.height);
    return c.toDataURL('image/jpeg', q);
  }
  document.querySelectorAll('input[type=file][data-shelf-photo]').forEach(function (input) {
    input.addEventListener('change', function () {
      var file = input.files && input.files[0];
      if (!file) return;
      var img = new Image();
      img.onload = function () {
        var form = input.form, big = shrink(img, 1000, 0.8);
        form.querySelector('[name=' + input.dataset.shelfPhoto + ']').value = big;
        var small = form.querySelector('[name=' + (input.dataset.shelfThumb || '_none') + ']');
        if (small) small.value = shrink(img, 220, 0.72);
        var box = input.closest('.camera');
        if (box) {
          var shown = box.querySelector('img') || box.insertBefore(document.createElement('img'), box.firstChild);
          shown.alt = ''; shown.src = big;
          var again = box.querySelector('.again'); if (again) again.hidden = false;
        }
        URL.revokeObjectURL(img.src);
        input.value = '';  // the shrunk copy is what's sent, not the full-size photo
      };
      img.src = URL.createObjectURL(file);
    });
  });

  // Show only the boxes that go with what's chosen: data-show-for="name:value value2".
  function refresh(form) {
    form.querySelectorAll('[data-show-for]').forEach(function (el) {
      var parts = el.dataset.showFor.split(':'), field = form.elements[parts[0]], now = '';
      if (field) now = field.length !== undefined && !field.tagName ? (Array.prototype.filter.call(field, function (r) { return r.checked; })[0] || {}).value || '' : field.value;
      var on = parts[1].split(' ').indexOf(now) !== -1 && !(el.parentElement && el.parentElement.closest('[data-show-for][hidden]'));
      el.hidden = !on;
      el.querySelectorAll('input,select').forEach(function (i) { i.disabled = !on; });
    });
  }
  document.querySelectorAll('form[data-shows]').forEach(function (form) {
    form.addEventListener('change', function () { refresh(form); });
    refresh(form);
  });

  // ---- Bolt math. Yards and what was paid give the cost a yard (and a fat quarter) as she types, and her shop price
  // beside it shows what she'd keep. The server works all of this out again exactly when the form is saved.
  function money(t) {
    t = (t || '').replace(/[$,\s]/g, '');
    return /^(\d+\.?\d*|\.\d+)$/.test(t) ? parseFloat(t) : null;
  }
  function yardsOf(t) {  // 3.5, 3 1/2, 3½, 1/2 yd
    t = (t || '').toLowerCase().trim();
    if (t.charAt(0) === '-') return null;
    var glyphs = {'⅛': '1/8', '¼': '1/4', '⅜': '3/8', '½': '1/2', '⅝': '5/8', '¾': '3/4', '⅞': '7/8', '⅓': '1/3', '⅔': '2/3'};
    Object.keys(glyphs).forEach(function (g) { t = t.split(g).join(' ' + glyphs[g]); });
    t = t.replace(/\s*(yards?|yds?\.?)$/, '').replace(/-/g, ' ').trim();
    var m = /^(\d+(?:\.\d+)?|\.\d+)?\s*(?:(\d+)\s*\/\s*(\d+))?$/.exec(t);
    if (!m || (m[1] === undefined && m[2] === undefined) || (m[3] !== undefined && +m[3] === 0)) return null;
    return (m[1] ? parseFloat(m[1]) : 0) + (m[2] ? m[2] / m[3] : 0);
  }
  function usd(cents) {
    var c = Math.round(Math.abs(cents));
    return (cents < 0 ? '−' : '') + '$' + Math.floor(c / 100).toLocaleString('en-US') + '.' + ('0' + (c % 100)).slice(-2);
  }
  function val(form, name) {  // what's typed or chosen now. A box that's switched off (hidden) doesn't count.
    var f = form.elements[name];
    if (!f) return '';
    if (f.length !== undefined && !f.tagName) {
      var on = Array.prototype.filter.call(f, function (x) { return x.type === 'radio' ? x.checked : !x.disabled; })[0];
      return on ? on.value : '';
    }
    return f.type === 'checkbox' ? (f.checked ? f.value : '') : f.value;
  }
  var PER = {yd: 'a yard', fq: 'a fat quarter', pc: 'each'};

  function keeps(form, cost) {  // cost: cents for {yd, fq, pc}, null where it isn't known
    var fee = parseFloat(form.dataset.feePct || '0') / 100;
    form.querySelectorAll('[data-keep]').forEach(function (p) {
      var way = p.dataset.keep, price = money(val(form, 'price_' + way)), c = cost[way];
      p.textContent = '';
      if (c === null || c === undefined) { if (price) p.textContent = 'No cost yet, so there’s no telling what you keep.'; return; }
      if (!price) { p.textContent = 'Costs you ' + usd(c) + ' ' + PER[way] + '.'; return; }
      var cents = Math.round(price * 100), kept = cents - Math.round(cents * fee) - Math.round(c);
      p.textContent = 'Costs you ' + usd(c) + '. ';
      var b = document.createElement('b'); b.className = kept < 0 ? 'bad' : 'good'; b.textContent = 'You keep ' + usd(kept) + ' ' + PER[way] + '.';
      p.appendChild(b);
    });
  }

  document.querySelectorAll('form[data-costmath]').forEach(function (form) {
    var el = form.elements, line = form.querySelector('[data-costline]'), d = form.dataset;
    var fixed = d.costYd !== undefined || d.costFq !== undefined || d.costPc !== undefined;  // the fabric's own page: the cost is already known
    function num(x) { return x === undefined || x === '' ? null : parseFloat(x); }
    function work(typed) {
      if (fixed) { keeps(form, {yd: num(d.costYd), fq: num(d.costFq), pc: num(d.costPc)}); return; }
      var unit = val(form, 'unit') || 'yd', state = val(form, 'cost'), per = null;
      var qty = unit === 'yd' ? yardsOf(val(form, 'qty')) : money(val(form, 'qty'));
      if (typed === 'cost_total' || typed === 'cost_each') el.cost_by.value = typed === 'cost_total' ? 'total' : 'each';
      var total = money(el.cost_total.value), each = money(el.cost_each.value), by = el.cost_by.value || (el.cost_total.value ? 'total' : 'each');
      if (state === 'known' || state === 'estimated') {
        if (by === 'total' && total !== null && qty) {
          per = total * 100 / qty;
          if (typed) el.cost_each.value = (per / 100).toFixed(2);
        } else if (by === 'each' && each !== null) {
          per = each * 100;
          if (typed && qty) el.cost_total.value = (each * qty).toFixed(2);
        }
      }
      if (line) {
        line.hidden = per === null;
        if (per !== null) line.textContent = 'That’s ' + usd(per) + (unit === 'yd' ? ' a yard' : ' each') + (unit === 'yd' && d.canFq !== undefined ? ', or ' + usd(per / 4) + ' a fat quarter.' : '.');
      }
      keeps(form, {yd: unit === 'yd' ? per : null, fq: unit === 'yd' ? (per === null ? null : per / 4) : null, pc: unit === 'pc' ? per : null});
    }
    form.addEventListener('input', function (e) { work(e.target.name); });
    form.addEventListener('change', function (e) { work(e.target.name); });
    work('');
  });

  // The same sum on a purchase: "1 bolt of 15 yards for $97.50" is $6.50 a yard, or $1.63 a fat quarter.
  document.querySelectorAll('form[data-buymath]').forEach(function (form) {
    var line = form.querySelector('[data-costline]');
    function work() {
      var how = val(form, 'how'), total = money(val(form, 'total')), n = money(val(form, 'count')) || 1, per = null, words = '';
      if (how === 'yards' || how === 'bolt') {
        var yd = yardsOf(val(form, 'amount'));
        if (yd && total !== null) { per = total * 100 / (yd * (how === 'bolt' ? n : 1)); words = usd(per) + ' a yard' + (form.dataset.canFq !== undefined ? ', or ' + usd(per / 4) + ' a fat quarter' : ''); }
      } else {
        var count = money(val(form, 'amount'));
        if (count && total !== null) { per = total * 100 / (count * (how === 'bundle' ? n : 1)); words = usd(per) + (how === 'fq' || (how === 'bundle' && form.dataset.canFq !== undefined) ? ' a fat quarter' : ' each'); }
      }
      line.hidden = per === null;
      line.textContent = per === null ? '' : 'That’s ' + words + '.';
    }
    form.addEventListener('input', work);
    form.addEventListener('change', work);
    work();
  });

  // The fabric picker on a recipe: type a few letters, pick from the list.
  document.querySelectorAll('.finder').forEach(function (box) {
    var input = box.querySelector('input[type=text]'), list = box.querySelector('.found'), form = input.form, timer = null, seq = 0;
    var hidden = form.querySelector('[name=material_id]'), unit = form.querySelector('[name=unit]');
    function pick(m) {
      hidden.value = m.id; unit.value = m.unit; input.value = m.name; list.hidden = true; list.textContent = '';
      refresh(form);
    }
    function look() {
      var mine = ++seq;
      fetch(box.dataset.url + '?q=' + encodeURIComponent(input.value), {credentials: 'same-origin'}).then(function (r) { return r.json(); }).then(function (ms) {
        if (mine !== seq) return;
        list.textContent = '';
        ms.forEach(function (m) {
          var b = document.createElement('button'); b.type = 'button';
          var sw = document.createElement('span'); sw.className = 'sw';
          if (m.thumb) { var i = document.createElement('img'); i.src = m.thumb; i.alt = ''; sw.appendChild(i); } else { sw.textContent = m.name.slice(0, 1).toUpperCase(); }
          var words = document.createElement('span');
          var name = document.createElement('b'); name.textContent = m.name;
          var more = document.createElement('div'); more.className = 'muted'; more.textContent = [m.kind, m.more].filter(Boolean).join(' · ');
          words.appendChild(name); words.appendChild(more); b.appendChild(sw); b.appendChild(words);
          b.addEventListener('click', function () { pick(m); });
          list.appendChild(b);
        });
        if (!ms.length) { var none = document.createElement('div'); none.className = 'muted'; none.style.padding = '10px'; none.textContent = 'Nothing on the shelf by that name yet.'; list.appendChild(none); }
        list.hidden = false;
      });
    }
    input.addEventListener('input', function () { hidden.value = ''; unit.value = ''; refresh(form); clearTimeout(timer); timer = setTimeout(look, 180); });
    input.addEventListener('focus', function () { if (!hidden.value) look(); });
    document.addEventListener('click', function (e) { if (!box.contains(e.target)) list.hidden = true; });
  });
})();
