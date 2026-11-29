fetch('/api/about').then((response) => {
  if (!response.ok) throw new Error('About request failed');
  return response.json();
}).then((about) => {
  for (const key of ['name', 'version', 'author', 'license']) {
    document.getElementById('about-' + key).textContent = about[key] || '';
  }
}).catch(() => {});
