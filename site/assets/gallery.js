const search = document.getElementById('q');
const cards = [...document.querySelectorAll('.deck')];
const section = document.querySelector('main section');
const resultTitle = document.getElementById('more');
const statusMessage = document.getElementById('status');
let clearStatus;

function filterDecks() {
  const term = search.value.trim().toLowerCase();
  let matches = 0;
  let tiles = 0;
  for (const card of cards) {
    const text = [card.dataset.slug, card.dataset.author, card.textContent].join(' ').toLowerCase().replace(/\s+/g, ' ');
    card.hidden = !text.includes(term);
    if (!card.hidden) {
      matches++;
      if (card.classList.contains('tile')) tiles++;
    }
  }
  document.getElementById('no-results').hidden = matches > 0;
  section.hidden = !tiles;
  resultTitle.textContent = term ? 'Matching decks' : 'More decks';
}

function clearSearch() {
  search.value = '';
  filterDecks();
  search.focus();
}

search.parentElement.hidden = !cards.length;
search.addEventListener('input', filterDecks);
document.getElementById('reset').addEventListener('click', clearSearch);
document.addEventListener('keydown', event => {
  if (event.key === '/' && event.target !== search && !event.ctrlKey && !event.metaKey && !event.altKey) {
    event.preventDefault();
    search.focus();
  }
  if (event.key === 'Escape' && event.target === search) clearSearch();
});

for (const button of document.querySelectorAll('[data-copy]')) {
  let restore;
  button.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(button.dataset.copy);
    } catch {
      window.prompt('Copy this deck link', button.dataset.copy);
      return;
    }
    clearTimeout(restore);
    clearTimeout(clearStatus);
    button.classList.add('copied');
    statusMessage.textContent = 'Link copied';
    restore = setTimeout(() => button.classList.remove('copied'), 1800);
    clearStatus = setTimeout(() => { statusMessage.textContent = ''; }, 1800);
  });
}
