"use strict";

const byId = (id) => document.getElementById(id);
const platformNames = {anibis: "Anibis", ricardo: "Ricardo"};
const statusNames = {draft: "Draft", listed: "Listed", sold: "Sold"};
const state = {items: [], filter: "all", today: "", item: null};
const detail = byId("item-detail");
const detailBody = byId("detail-body");
const itemEditor = byId("item-editor");
const itemForm = byId("item-form");
const listingEditor = byId("listing-editor");
const listingForm = byId("listing-form");
const currency = new Intl.NumberFormat("en-CH", {style: "currency", currency: "CHF"});
const dateFormat = new Intl.DateTimeFormat("en-GB", {dateStyle: "medium", timeZone: "UTC"});
let inventoryRequest = 0;
let detailRequest = 0;
let itemBeingEdited = null;
let listingBeingEdited = null;
let noticeTimer;

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function button(label, action, className) {
  const element = node("button", className, label);
  element.type = "button";
  element.addEventListener("click", action);
  return element;
}

function photoURL(id) {
  return "/api/photos/" + id;
}

async function api(path, method = "GET", data) {
  const headers = {};
  let body;
  if (method !== "GET") headers["X-Tracker-Request"] = "1";
  if (data instanceof Blob) {
    headers["Content-Type"] = "application/octet-stream";
    body = data;
  } else if (data !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(data);
  }
  const response = await fetch(path, {method, headers, body});
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(result.error || "The tracker could not complete the request. Try again.");
  }
  return result;
}

function errorText(element, message = "") {
  element.textContent = message;
  element.hidden = !message;
}

function notify(message) {
  const region = byId("notice");
  region.textContent = message;
  region.hidden = false;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { region.hidden = true; }, 3600);
}

function statusOf(item) {
  if (item.sold_on) return "sold";
  return Object.keys(item.listings).length ? "listed" : "draft";
}

function statusBadge(item) {
  const status = statusOf(item);
  return node("span", "status status-" + status, statusNames[status]);
}

function formatPrice(cents) {
  return currency.format(cents / 100);
}

function utcDate(value) {
  return new Date(value + "T00:00:00Z");
}

function daysSince(value, today) {
  return Math.max(0, Math.round((utcDate(today) - utcDate(value)) / 86400000));
}

function daysText(days) {
  if (!days) return "Today";
  return days === 1 ? "1 day" : days + " days";
}

function oldestAge(item) {
  if (statusOf(item) !== "listed") return -1;
  return Math.max(...Object.values(item.listings).map((listing) => daysSince(listing.listed_on, state.today)));
}

function renderInventory() {
  const query = byId("search").value.trim().toLocaleLowerCase();
  const counts = {all: state.items.length, draft: 0, listed: 0, sold: 0};
  for (const item of state.items) counts[statusOf(item)]++;
  for (const control of byId("status-filters").querySelectorAll("button")) {
    const key = control.dataset.filter;
    control.setAttribute("aria-pressed", String(state.filter === key));
    control.querySelector("span").textContent = counts[key];
  }
  const items = state.items.filter((item) => (
    (state.filter === "all" || statusOf(item) === state.filter)
    && (item.title + " " + item.category).toLocaleLowerCase().includes(query)
  ));
  const sort = byId("sort").value;
  if (sort === "title") items.sort((a, b) => a.title.localeCompare(b.title, "en-CH"));
  if (sort === "oldest") items.sort((a, b) => oldestAge(b) - oldestAge(a));
  byId("result-count").textContent = items.length === 1 ? "1 item" : items.length + " items";
  byId("table-wrap").hidden = items.length === 0;
  byId("item-rows").replaceChildren(...items.map(itemRow));

  const empty = byId("empty");
  empty.hidden = items.length > 0;
  if (items.length > 0) return;
  if (!state.items.length) {
    empty.replaceChildren(
      node("strong", "", "No items yet"),
      node("p", "", "Add an item to save its listing details, photos and asking prices."),
      button("Add your first item", () => editItem(), "primary"),
    );
  } else {
    empty.replaceChildren(node("strong", "", "No matching items"), button("Clear filters", () => {
      state.filter = "all";
      byId("search").value = "";
      renderInventory();
    }));
  }
}

function photoImage(id, className, alt) {
  const image = node("img", className);
  image.alt = alt;
  image.loading = "lazy";
  image.decoding = "async";
  image.src = photoURL(id);
  return image;
}

function itemRow(item) {
  const row = node("tr");
  const nameCell = node("td", "item-name");
  nameCell.append(button(item.title, () => openItem(item.id)));
  if (item.category) nameCell.append(node("div", "item-category", item.category));
  const statusCell = node("td");
  statusCell.append(statusBadge(item));
  row.append(nameCell, statusCell);
  for (const platform of Object.keys(platformNames)) {
    const listing = item.listings[platform];
    row.append(node("td", "price-cell" + (listing ? "" : " muted"), listing ? formatPrice(listing.price_cents) : "—"));
  }
  const age = oldestAge(item);
  const ageCell = node("td", "age-cell");
  const ageLabel = node("span", age < 0 ? "muted" : age >= 30 ? "stale" : "", age < 0 ? "—" : daysText(age));
  if (age >= 30) ageLabel.title = "Listed for at least 30 days";
  ageCell.append(ageLabel);
  row.append(ageCell);
  return row;
}

async function refreshInventory() {
  const request = ++inventoryRequest;
  try {
    const data = await api("/api/items");
    if (inventoryRequest !== request) return;
    state.items = data.items;
    state.today = data.today;
    errorText(byId("page-error"));
    renderInventory();
  } catch (error) {
    if (inventoryRequest !== request) return;
    errorText(byId("page-error"), error.message);
    byId("empty").hidden = true;
  }
}

async function openItem(id, message, keepScroll = false) {
  const request = ++detailRequest;
  const previousScroll = detail.scrollTop;
  if (!detail.open) {
    byId("detail-title").textContent = "Loading item…";
    byId("detail-status").replaceChildren();
    detailBody.replaceChildren();
    detail.showModal();
  }
  try {
    const item = await api("/api/items/" + id);
    if (request !== detailRequest || !detail.open) return;
    state.item = item;
    renderDetail(item, message);
    detail.scrollTop = keepScroll ? previousScroll : 0;
  } catch (error) {
    if (request !== detailRequest || !detail.open) return;
    byId("detail-title").textContent = "Could not open item";
    byId("detail-status").replaceChildren();
    detailBody.replaceChildren(node("p", "error", error.message), button("Try again", () => openItem(id)));
  }
}

function addField(grid, label, value, wide = false) {
  if (!value) return;
  const field = node("div", wide ? "wide" : "");
  field.append(node("dt", "", label), node("dd", "", value));
  grid.append(field);
}

function sectionHeading(label, ...controls) {
  const heading = node("div", "section-heading");
  const actions = node("div", "section-actions");
  actions.append(...controls);
  heading.append(node("h3", "", label), actions);
  return heading;
}

function detailStatus(message, isError = false) {
  const region = byId("detail-feedback");
  if (!region) return;
  region.classList.toggle("error", isError);
  region.textContent = message;
}

async function copyText(text) {
  try {
    if (!navigator.clipboard) throw new Error("Clipboard unavailable");
    await navigator.clipboard.writeText(text);
    detailStatus("Copied.");
  } catch {
    const target = document.activeElement;
    const input = node("textarea", "sr-only");
    input.value = text;
    detail.append(input);
    input.select();
    let copied = false;
    try { copied = document.execCommand("copy"); } catch { /* Clipboard unavailable. */ }
    input.remove();
    target?.focus();
    detailStatus(copied ? "Copied." : "Clipboard unavailable. Select the listing text and copy it manually.", !copied);
  }
}

function renderDetail(item, message) {
  byId("detail-title").textContent = item.title;
  byId("detail-status").replaceChildren(statusBadge(item));
  const actions = node("div", "detail-actions");
  actions.append(
    button("Edit details", () => editItem(item)),
    button(item.sold_on ? "Mark as unsold" : "Mark as sold", (event) => updateSold(item, event.currentTarget)),
  );

  const details = node("section", "detail-section");
  const publicFields = [
    ["Title", item.title, true],
    ["Category", item.category],
    ["Condition", item.condition],
    ["Description", item.description, true],
    ["Location", item.location],
    ["Pickup or shipping", item.delivery],
  ];
  const listingText = [item.title, item.description, ...publicFields.slice(1).filter(([label, value]) =>
    value && label !== "Description").map(([label, value]) => label + ": " + value)].filter(Boolean).join("\n\n");
  const copyDescription = item.description ? [button("Copy description", () => copyText(item.description))] : [];
  const grid = node("dl", "detail-grid");
  for (const [label, value, wide] of publicFields) addField(grid, label, value, wide);
  addField(grid, "Private notes", item.notes, true);
  details.append(sectionHeading("Listing details", button("Copy title", () => copyText(item.title)),
    ...copyDescription, button("Copy all", () => copyText(listingText))), grid);

  const listings = node("section", "detail-section");
  const cards = node("div", "listing-grid");
  for (const platform of Object.keys(platformNames)) cards.append(renderListing(item, platform));
  listings.append(sectionHeading("Prices & history"), cards);

  const footer = node("section", "detail-section");
  footer.append(button("Delete item", (event) => deleteItem(item, event.currentTarget), "danger"));
  const feedback = node("p", "local-status detail-notice", message || "");
  feedback.id = "detail-feedback";
  feedback.setAttribute("role", "status");
  detailBody.replaceChildren(actions, feedback, details, listings, renderPhotos(item), footer);
}

function renderListing(item, platform) {
  const listing = item.listings[platform];
  const card = node("article", "listing-card");
  card.append(node("h4", "", platformNames[platform]));
  if (!listing) {
    card.append(node("p", "listing-meta", "No listing recorded"),
      nodeActions(button("Record listing", () => editListing(item, platform))));
    return card;
  }
  const latest = listing.history[0];
  card.append(node("p", "price", formatPrice(latest.price_cents)));
  const listedDate = dateFormat.format(utcDate(listing.listed_on));
  const age = daysSince(listing.listed_on, item.today);
  const since = item.sold_on ? "" : " · " + (age ? daysText(age) : "today");
  card.append(node("p", "listing-meta", "Listed " + listedDate + since));
  const controls = nodeActions(button("Update listing", () => editListing(item, platform)));
  if (listing.url) {
    const link = node("a", "button-link", "Open listing");
    link.href = listing.url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    controls.append(link);
  }
  card.append(controls);
  const log = node("details");
  log.open = true;
  log.append(node("summary", "", "Price history"));
  const historyList = node("ol", "history");
  for (const entry of listing.history) {
    const row = node("li");
    const time = node("time", "muted", dateFormat.format(utcDate(entry.effective_on)));
    time.dateTime = entry.effective_on;
    row.append(time, node("span", "", formatPrice(entry.price_cents)));
    historyList.append(row);
  }
  log.append(historyList);
  card.append(log);
  return card;
}

function nodeActions(...controls) {
  const actions = node("div", "section-actions");
  actions.append(...controls);
  return actions;
}

function renderPhotos(item) {
  const photos = node("section", "detail-section");
  const picker = node("input");
  picker.type = "file";
  picker.accept = "image/jpeg,image/png,image/webp,image/gif,image/avif,image/heic,.heic,.heif";
  picker.multiple = true;
  picker.hidden = true;
  const add = button("Add photos", () => picker.click());
  add.disabled = item.photos.length >= 16;
  picker.addEventListener("change", () => uploadPhotos(item, picker, add, status));
  photos.append(sectionHeading("Photos", add), picker);
  const note = item.photos.length
    ? item.photos.length + " of 16 photos · up to 12 MB each"
    : "No photos added · up to 16 photos, 12 MB each";
  const status = node("p", "photo-help", note);
  status.setAttribute("role", "status");
  photos.append(status);
  const gallery = node("div", "photo-grid");
  for (const photo of item.photos) {
    const card = node("article", "photo-card");
    const thumb = node("div", "photo-thumb");
    const image = photoImage(photo.id, "", photo.filename);
    image.addEventListener("error", () => thumb.replaceChildren(node("span", "", "Preview unavailable")));
    thumb.append(image);
    const meta = node("div", "photo-meta");
    const download = node("a", "button-link", "Download");
    download.href = photoURL(photo.id) + "?download=1";
    download.download = photo.filename;
    const remove = button("Remove", (event) => removePhoto(item, photo, event.currentTarget), "danger");
    remove.setAttribute("aria-label", "Remove " + photo.filename);
    meta.append(node("p", "", photo.filename), nodeActions(download, remove));
    card.append(thumb, meta);
    gallery.append(card);
  }
  if (item.photos.length) photos.append(gallery);
  return photos;
}

async function uploadPhotos(item, picker, add, status) {
  const files = Array.from(picker.files);
  if (!files.length) return;
  const capacity = 16 - item.photos.length;
  let saved = 0;
  const errors = [];
  add.disabled = true;
  try {
    for (const [index, file] of files.slice(0, capacity).entries()) {
      status.textContent = "Uploading " + (index + 1) + " of " + Math.min(capacity, files.length) + "…";
      try {
        if (file.size > 12 * 1024 * 1024) throw new Error("This photo exceeds 12 MB.");
        await api("/api/items/" + item.id + "/photos?filename=" + encodeURIComponent(file.name), "POST", file);
        saved++;
      } catch (error) {
        errors.push(file.name + ": " + error.message);
      }
    }
    if (files.length > capacity) errors.push("An item can have up to 16 photos.");
    const feedback = [saved ? saved + (saved === 1 ? " photo added." : " photos added.") : "", ...errors].filter(Boolean).join(" ");
    if (saved) await refreshInventory();
    if (detail.open && state.item?.id === item.id) {
      if (saved) await openItem(item.id, feedback, true);
      if (errors.length) detailStatus(feedback, true);
    }
  } finally {
    picker.value = "";
    add.disabled = false;
    if (!saved) status.textContent = item.photos.length + " of 16 photos · up to 12 MB each";
  }
}

async function removePhoto(item, photo, control) {
  if (!window.confirm("Remove “" + photo.filename + "” from this item?")) return;
  await itemAction(item, control, () => api(photoURL(photo.id), "DELETE"), "Photo removed.");
}

async function updateSold(item, control) {
  const sold = !item.sold_on;
  await itemAction(item, control, () => api("/api/items/" + item.id + "/sold", "PUT", {sold}),
    sold ? "Marked as sold." : "Marked as unsold.");
}

async function itemAction(item, control, action, message) {
  control.disabled = true;
  try {
    await action();
    await refreshInventory();
    if (detail.open && state.item?.id === item.id) await openItem(item.id, message, true);
  } catch (error) {
    detailStatus(error.message, true);
  } finally {
    control.disabled = false;
  }
}

async function deleteItem(item, control) {
  if (!window.confirm("Delete “" + item.title + "” and its photos and price history?")) return;
  control.disabled = true;
  try {
    await api("/api/items/" + item.id, "DELETE");
    if (detail.open && state.item?.id === item.id) detail.close();
    notify("Item deleted.");
    await refreshInventory();
  } catch (error) {
    detailStatus(error.message, true);
  } finally {
    control.disabled = false;
  }
}

function editItem(item = null) {
  itemBeingEdited = item;
  itemForm.reset();
  errorText(byId("item-form-error"));
  byId("editor-title").textContent = item ? "Edit item" : "Add item";
  if (item) {
    for (const name of ["title", "category", "condition", "description", "location", "delivery", "notes"]) {
      itemForm.elements.namedItem(name).value = item[name];
    }
  }
  itemEditor.showModal();
}

function editListing(item, platform) {
  const listing = item.listings[platform];
  const latest = listing?.history[0];
  listingBeingEdited = {id: item.id, platform, revision: latest?.id ?? null};
  listingForm.reset();
  errorText(byId("listing-form-error"));
  byId("listing-title").textContent = (listing ? "Update " : "Record ") + platformNames[platform] + " listing";
  const fields = listingForm.elements;
  fields.price.value = latest ? (latest.price_cents / 100).toFixed(2) : "";
  fields.url.value = listing?.url || "";
  byId("listed-date").hidden = Boolean(listing);
  fields.listed_on.disabled = Boolean(listing);
  fields.listed_on.value = item.today;
  fields.listed_on.max = item.today;
  byId("price-date").hidden = !listing;
  fields.effective_on.disabled = !listing;
  fields.effective_on.value = item.today;
  fields.effective_on.min = latest?.effective_on || "";
  fields.effective_on.max = item.today;
  listingEditor.showModal();
}

function wireForm(form, dialog, errorRegion, save) {
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const submit = form.querySelector('button[type="submit"]');
    if (submit.disabled) return;
    const fields = Object.fromEntries(new FormData(form));
    submit.disabled = true;
    errorText(errorRegion);
    try {
      const result = await save(fields);
      dialog.close();
      await refreshInventory();
      await openItem(result.id, result.message);
    } catch (error) {
      errorText(errorRegion, error.message);
    } finally {
      submit.disabled = false;
    }
  });
  dialog.addEventListener("cancel", (event) => {
    if (form.querySelector('button[type="submit"]').disabled) event.preventDefault();
  });
}

wireForm(itemForm, itemEditor, byId("item-form-error"), async (fields) => {
  const item = itemBeingEdited;
  if (item) {
    await api("/api/items/" + item.id, "PUT", fields);
    return {id: item.id, message: "Item saved."};
  }
  const created = await api("/api/items", "POST", fields);
  state.filter = "all";
  byId("search").value = "";
  return {id: created.id, message: "Item added."};
});

wireForm(listingForm, listingEditor, byId("listing-form-error"), async (fields) => {
  const {id, platform, revision} = listingBeingEdited;
  await api("/api/items/" + id + "/" + platform, "PUT", {...fields, revision});
  return {id, message: platformNames[platform] + " listing saved."};
});

for (const close of document.querySelectorAll("[data-close]")) {
  close.addEventListener("click", () => {
    const dialog = close.closest("dialog");
    if (!dialog.querySelector('button[type="submit"]:disabled')) dialog.close();
  });
}
detail.addEventListener("close", () => {
  if (!detail.open) {
    detailRequest++;
    state.item = null;
  }
});
byId("add-item").addEventListener("click", () => editItem());
byId("search").addEventListener("input", renderInventory);
byId("sort").addEventListener("change", renderInventory);
byId("status-filters").addEventListener("click", (event) => {
  const control = event.target.closest("button[data-filter]");
  if (!control) return;
  state.filter = control.dataset.filter;
  renderInventory();
});
refreshInventory();
