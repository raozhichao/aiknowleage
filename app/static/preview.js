(function () {
  var videos = document.querySelectorAll("[data-preview-video]");
  videos.forEach(function (video) {
    video.addEventListener("error", function () {
      var note = document.querySelector("[data-video-error]");
      if (note) note.hidden = false;
    });
  });
})();
