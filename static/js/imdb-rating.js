// IMDb rating badges (the imdb_badge macro): the first time a card is
// hovered or focused, ask /imdb-rating for its title's rating.
(function () {
  'use strict';

  function load(card) {
    var badge = card && card.querySelector('.imdb-rating[data-imdb]:not([data-asked])');
    if (!badge) return;
    badge.dataset.asked = '1';
    fetch('/imdb-rating?imdb=' + encodeURIComponent(badge.dataset.imdb) + '&type=' + encodeURIComponent(badge.dataset.type || 'movie'))
      .then(function (resp) { return resp.ok ? resp.json() : {}; })
      .then(function (data) { if (data.rating) badge.textContent = data.rating; })
      .catch(function () { delete badge.dataset.asked; });  // try again next hover
  }

  load(document.querySelector('.title-head'));  // a title's own page shows it at once
  document.addEventListener('mouseover', function (e) { load(e.target.closest('.card')); });
  document.addEventListener('focusin', function (e) { load(e.target.closest('.card')); });
})();
