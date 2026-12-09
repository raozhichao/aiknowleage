(function () {
  var select = document.querySelector("[data-item-type]");
  if (!select) return;
  var fileField = document.querySelector("[data-file-field]");
  var githubField = document.querySelector("[data-github-field]");
  function sync() {
    var github = select.value === "github";
    if (fileField) fileField.hidden = github;
    if (githubField) githubField.hidden = !github;
  }
  select.addEventListener("change", sync);
  sync();
})();
