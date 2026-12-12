(function () {
  'use strict';

  var meta = document.querySelector('meta[name="csrf-token"]');
  var csrfToken = meta ? meta.content : null;

  function showError(box, message) {
    var old = box.querySelector('.mark-error');
    if (old) old.remove();
    if (!message) return;
    var el = document.createElement('p');
    el.className = 'mark-error';
    el.setAttribute('role', 'alert');
    el.textContent = 'Not marked: ' + message;
    box.appendChild(el);
  }

  function mark(box, when) {
    if (box.classList.contains('saving')) return;
    box.classList.add('saving');
    showError(box, null);
    fetch('/watched', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken },
      body: JSON.stringify({ imdb: box.dataset.imdb, when: when }),
    })
      .then(function (resp) {
        return resp.json().then(function (data) {
          if (!resp.ok) throw new Error(data.error || 'Trakt did not accept it');
          var note = document.createElement('p');
          note.className = 'watched-note';
          note.setAttribute('role', 'status');
          note.textContent = when === 'released' ? '✓ Watched on release' : '✓ Watched just now';
          box.closest('.card').classList.add('watched');
          box.replaceWith(note);
        });
      })
      .catch(function (err) {
        box.classList.remove('saving');
        showError(box, err.message);
      });
  }

  document.querySelectorAll('.mark-watched').forEach(function (box) {
    box.addEventListener('click', function (e) {
      var when = e.target.dataset && e.target.dataset.when;
      if (when) mark(box, when);
    });
  });
})();
