// Uploads the chosen .tex files without a file-upload library: their text is read here in the browser and sent with
// the form as file.N.name and file.N.latex (the file box itself has no name, so it is never sent).
for (const form of document.querySelectorAll("form[data-upload]")) {
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const files = [...form.querySelector("input[type=file]").files];
    const most = Number(form.dataset.maxBytes);  // a form with a size limit: a bigger file is never read or sent
    if (most && files.some((file) => file.size > most)) {
      form.querySelector("[data-too-big]").hidden = false;
      form.querySelector("input[type=file]").value = "";  // so pasting the text instead can be saved
      setTimeout(() => form.dispatchEvent(new Event("input")));  // nothing was saved: keep the "Leave page?" warning
      return;
    }
    for (const [number, file] of files.entries()) {
      for (const [name, value] of [["name", file.name], ["latex", await file.text()]]) {
        const field = document.createElement("input");
        Object.assign(field, { type: "hidden", name: `file.${number}.${name}`, value });
        form.append(field);
      }
    }
    form.submit();
  });
}
