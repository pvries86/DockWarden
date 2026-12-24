// Left and right arrow go to the previous and next problem. Alt+arrow stays the back button of the browser.
addEventListener("keydown", e => {
  if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || e.repeat || !["ArrowLeft", "ArrowRight"].includes(e.key)) return;
  document.querySelector(`.pager a[rel=${e.key === "ArrowLeft" ? "prev" : "next"}]`)?.click();
});
