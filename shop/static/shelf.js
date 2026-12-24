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
