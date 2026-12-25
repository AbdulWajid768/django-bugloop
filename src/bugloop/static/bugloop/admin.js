// Puts a saved reply into the public reply box, for editing before it is sent.
"use strict";
document.addEventListener("DOMContentLoaded", () => {
  const select = document.getElementById("id_saved_reply");
  const box = document.getElementById("id_public_reply");
  if (!select || !box) return;
  select.addEventListener("change", () => {
    const text = select.selectedOptions[0]?.dataset.body;
    if (!text) return;
    box.value = box.value.trim() ? `${box.value.trimEnd()}\n\n${text}` : text;
    select.selectedIndex = 0;
    box.focus();
  });
});
