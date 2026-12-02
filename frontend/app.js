const data = {
  user: null,
  groups: [],
  students: [],
  organizations: [],
  supervisors: [],
  practices: [],
  archivedPractices: [],
  assignmentsByPractice: new Map(),
};

const ROUTES = new Set(["overview", "imports", "practice", "assignments", "review", "documents", "templates"]);
const SELECT_ALL_PRACTICES_VALUE = "__select_all_practices__";
const PAYMENT_TYPE_OPTIONS = ["С оплатой", "Без оплаты"];
const GRADE_OPTIONS = [
  { label: "не выставлена", value: "" },
  { label: "5 (отлично)", value: "5" },
  { label: "4 (хорошо)", value: "4" },
  { label: "3 (удовлетворит.)", value: "3" },
  { label: "2 (неудовлетворит.)", value: "2" },
];
const REVIEW_DESCRIPTION_SETUP = "Выберите учебную группу для проверки и редактирования данных перед формированием документов.";
const REVIEW_DESCRIPTION_TABLE = "Проверьте и при необходимости отредактируйте данные перед формированием документов.";
const MAX_IMPORT_SIZE = 5 * 1024 * 1024;
const IMPORT_CONFIG = {
  students: {
    endpoint: "/import/students",
    extension: ".xlsx",
    requirements: ".xlsx · до 5 МБ · группа и номера зачёток обязательны",
  },
  organizations: {
    endpoint: "/import/organizations",
    extension: ".txt",
    requirements: "UTF-8 или CP1251 · UTF-8 конвертируется · до 5 МБ · одна организация на строку",
  },
  gradesheets: {
    endpoint: "/import/gradesheets",
    extension: ".pdf",
    requirements: ".pdf · до 5 МБ · текстовая ведомость с группой и оценками",
  },
};
const DOCUMENT_CONFIG = {
  directions: { endpoint: "/documents/directions", label: "Направления", filename: "directions.docx" },
  order: { endpoint: "/documents/order", label: "Приказ", filename: "order.docx" },
  report: { endpoint: "/documents/report", label: "Отчёт", filename: "report.docx" },
};
const TEMPLATE_CONFIG = {
  direction: { label: "Направления", filename: "Direction_template.docx" },
  order: { label: "Приказ", filename: "Order_template.docx" },
  report: { label: "Отчёт", filename: "Report_template.docx" },
};

const importState = {
  type: "students",
  file: null,
  uploadFile: null,
  result: null,
  validating: false,
  uploading: false,
  validationId: 0,
};
const documentHistory = [];
const choiceInstances = new WeakMap();
const organizationSearchTerms = new WeakMap();
const organizationActionFrames = new WeakMap();
let authMode = "login";
let currentRoute = "overview";
let showingArchivedPractices = false;
let distributionRequestId = 0;
let reviewRequestId = 0;
let documentSequence = 0;
let toastTimer;
let organizationCreateRequestPending = false;
let organizationDialogSelect = null;
let organizationDialogOpener = null;

class ApiError extends Error {
  constructor(status, detail = "") {
    super(`HTTP ${status}`);
    this.status = status;
    this.detail = detail;
  }
}

function $(id) {
  return document.getElementById(id);
}

async function responseError(response) {
  let detail = "";
  try {
    const body = await response.json();
    if (typeof body.detail === "string") {
      detail = body.detail;
    }
  } catch {
    detail = "";
  }
  return new ApiError(response.status, detail);
}

async function api(url, options = {}) {
  let response;
  try {
    response = await fetch(url, { credentials: "same-origin", ...options });
  } catch (error) {
    throw new ApiError(0, error.message);
  }

  if (!response.ok) {
    const error = await responseError(response);
    if (response.status === 401 && !url.startsWith("/auth/")) {
      showLogin("Сессия истекла. Войдите снова.");
    }
    throw error;
  }

  if (response.status === 204) {
    return null;
  }
  return response.json();
}

function friendlyError(error, context = "general") {
  if (!(error instanceof ApiError) || error.status === 0) {
    return "Нет связи с сервером. Проверьте соединение и повторите.";
  }
  if (error.status === 401) {
    return context === "auth" ? "Неверный логин или пароль." : "Сессия истекла. Войдите снова.";
  }
  if (error.status === 403) {
    return "Недостаточно прав для этого действия.";
  }
  if (error.status === 409 && context === "auth") {
    return "Такой логин уже зарегистрирован. Выберите другой.";
  }
  if (error.status === 413) {
    return "Файл слишком большой. Максимальный размер — 5 МБ.";
  }
  if (context === "documents" && error.status === 400) {
    return "Не удалось сформировать документ. Проверьте выбранные практики и назначения студентов.";
  }
  if (error.status === 422) {
    return "Проверьте заполнение полей и повторите.";
  }
  if (error.status >= 500) {
    return "Сервер временно недоступен. Попробуйте ещё раз.";
  }
  if (context === "documents" && error.status === 404) {
    return "Для выбранных практик недостаточно данных. Проверьте распределение студентов.";
  }
  if (context === "import") {
    return error.detail || "Файл не прошёл проверку на сервере. Сверьте данные и повторите.";
  }
  if (context === "practice" && error.status === 404) {
    return "Группа не найдена. Обновите страницу и выберите группу снова.";
  }
  if (context === "assignments" && error.status === 404) {
    return "Не удалось найти студента, практику или организацию. Обновите данные.";
  }
  return "Не удалось выполнить действие. Повторите попытку.";
}

function showInline(id, text = "", isError = false) {
  const element = $(id);
  if (!element) {
    return;
  }
  element.textContent = text;
  element.hidden = !text;
  element.classList.toggle("error", isError);
  element.setAttribute("role", isError ? "alert" : "status");
  const retryId = id === "distribution-message" ? "distribution-retry" : `${id.replace("-message", "")}-retry`;
  const retryButton = $(retryId);
  if (retryButton) retryButton.hidden = !isError;
}

function showToast(text, isError = false) {
  const region = $("toast-region");
  region.replaceChildren();
  const toast = document.createElement("div");
  toast.className = `toast${isError ? " error" : ""}`;
  toast.setAttribute("role", isError ? "alert" : "status");
  toast.textContent = text;
  region.append(toast);
  window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => toast.remove(), 4500);
}

function setButtonBusy(button, busy, busyText) {
  if (busy) {
    button.dataset.originalText = button.textContent;
    button.textContent = busyText;
    button.disabled = true;
  } else {
    button.textContent = button.dataset.originalText || button.textContent;
    button.disabled = false;
    delete button.dataset.originalText;
  }
}

function formatNumber(value) {
  return new Intl.NumberFormat("ru-RU").format(value);
}

function plural(value, forms) {
  const mod100 = value % 100;
  const mod10 = value % 10;
  if (mod100 >= 11 && mod100 <= 14) return forms[2];
  if (mod10 === 1) return forms[0];
  if (mod10 >= 2 && mod10 <= 4) return forms[1];
  return forms[2];
}

function fillSelect(select, placeholder, options, preserve = true) {
  const previous = select.value;
  select.replaceChildren(new Option(placeholder, ""));
  options.forEach(({ label, value }) => select.add(new Option(label, String(value))));
  if (preserve && Array.from(select.options).some((option) => option.value === previous)) {
    select.value = previous;
  }
  syncChoices(select);
}

function syncChoices(select, deselectAll = true) {
  const choices = choiceInstances.get(select);
  if (!choices) return;
  choices.refresh(false, false, deselectAll);
}

function isOrganizationSelect(select) {
  return select.id === "distribution-bulk-organization"
    || select.matches('#distribution-body select[name="organization_id"]');
}

function isDistributionSelect(select) {
  return Boolean(select.closest("#assignments"));
}

function organizationSelects() {
  return [
    $("distribution-bulk-organization"),
    ...document.querySelectorAll('#distribution-body select[name="organization_id"]'),
  ].filter(Boolean);
}

function updateOrganizationSearchAction(select, choices, query, resultCount) {
  const searchTerm = query.trim();
  organizationSearchTerms.set(select, searchTerm);
  window.cancelAnimationFrame(organizationActionFrames.get(select));
  organizationActionFrames.set(select, window.requestAnimationFrame(() => {
    const choiceList = choices.choiceList.element;
    let action = choiceList.querySelector("[data-create-organization-action]");
    if (!action) {
      action = document.createElement("div");
      action.className = "choices__item choices__item--choice choices__item--selectable";
      action.dataset.createOrganizationAction = "true";
      action.setAttribute("role", "option");
      action.setAttribute("tabindex", "0");
      choiceList.append(action);
    }
    const currentSearch = choices.containerOuter.element.querySelector(".choices__input")?.value.trim();
    organizationSearchTerms.set(select, currentSearch || "");
    action.textContent = currentSearch
      ? `Добавить новое предприятие «${currentSearch}»`
      : "Добавить новое предприятие";
  }));
}

function bindOrganizationChoices(select, choices) {
  if (!isOrganizationSelect(select) || select.dataset.organizationChoicesBound) return;
  select.dataset.organizationChoicesBound = "true";

  select.addEventListener("search", (event) => {
    updateOrganizationSearchAction(
      select,
      choices,
      event.detail?.value || "",
      event.detail?.resultCount || 0,
    );
  });
  select.addEventListener("showDropdown", () => {
    updateOrganizationSearchAction(
      select,
      choices,
      choices.containerOuter.element.querySelector(".choices__input")?.value || "",
      choices.activeChoices.length,
    );
  });
  select.addEventListener("hideDropdown", () => {
    window.cancelAnimationFrame(organizationActionFrames.get(select));
    choices.choiceList.element.querySelector("[data-create-organization-action]")?.remove();
  });
  choices.choiceList.element.addEventListener("keydown", (event) => {
    if (
      event.key !== "Enter"
      || !event.target.closest("[data-create-organization-action]")
    ) return;
    event.preventDefault();
    event.stopPropagation();
    openOrganizationDialog(select);
  });
  choices.containerOuter.element.addEventListener("click", (event) => {
    if (!event.target.closest("[data-create-organization-action]")) return;
    event.preventDefault();
    event.stopPropagation();
    openOrganizationDialog(select);
  });
}

function openOrganizationDialog(select = null, triggerButton = null) {
  const choices = select ? choiceInstances.get(select) : null;
  if (select && !choices) return;
  if (organizationCreateRequestPending || $("organization-dialog").open) return;

  organizationDialogSelect = select;
  organizationDialogOpener = triggerButton || document.activeElement || select;
  $("organization-form").reset();
  showOrganizationNameError("");
  $("organization-name").value = select ? organizationSearchTerms.get(select) || "" : "";
  $("organization-dialog").showModal();
  $("organization-name").focus();
}

function showOrganizationNameError(message) {
  const field = $("organization-name-field");
  const input = $("organization-name");
  const error = $("organization-name-error");
  field.classList.toggle("has-error", Boolean(message));
  input.setAttribute("aria-invalid", String(Boolean(message)));
  error.textContent = message;
  error.hidden = !message;
}

async function submitOrganization(event) {
  event.preventDefault();
  if (organizationCreateRequestPending) return;

  const name = $("organization-name").value.trim();
  if (!name) {
    showOrganizationNameError("Введите название предприятия.");
    $("organization-name").focus();
    return;
  }

  const address = $("organization-address").value.trim();
  const targetSelect = organizationDialogSelect;
  const triggerButton = organizationDialogOpener instanceof HTMLButtonElement
    ? organizationDialogOpener
    : null;
  organizationCreateRequestPending = true;
  organizationSelects().forEach((select) => choiceInstances.get(select)?.disable());
  if (triggerButton) setButtonBusy(triggerButton, true, "Сохранение…");
  $("organization-submit").disabled = true;
  $("organization-cancel").disabled = true;

  try {
    const organization = await api("/organizations/create", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name,
        address: address || null,
      }),
    });
    if (
      !organization
      || organization.id == null
      || typeof organization.name !== "string"
      || !(organization.address === null || typeof organization.address === "string")
    ) {
      throw new Error("Сервер вернул некорректные данные организации.");
    }

    const existingIndex = data.organizations.findIndex(
      (item) => String(item.id) === String(organization.id),
    );
    if (existingIndex === -1) data.organizations.push(organization);
    else data.organizations[existingIndex] = organization;
    $("organization-dialog").close();
    updateOrganizationSelectors(targetSelect, organization.id);
    renderOverview();
    showToast(targetSelect
      ? `Предприятие «${organization.name}» сохранено и выбрано.`
      : `Предприятие «${organization.name}» добавлено.`);
  } catch (error) {
    if (error.status !== 401) {
      const message = error instanceof ApiError
        ? friendlyError(error)
        : error.message || "Не удалось создать предприятие.";
      showOrganizationNameError(message);
    }
  } finally {
    organizationSelects().forEach((organizationSelect) => {
      choiceInstances.get(organizationSelect)?.enable();
    });
    if (triggerButton) setButtonBusy(triggerButton, false);
    $("organization-submit").disabled = false;
    $("organization-cancel").disabled = false;
    organizationCreateRequestPending = false;
  }
}

function closeOrganizationDialog() {
  if ($("organization-dialog").open) $("organization-dialog").close();
}

function restoreOrganizationDialogFocus() {
  const opener = organizationDialogOpener;
  organizationDialogSelect = null;
  organizationDialogOpener = null;
  if (!$("app-shell").hidden && opener?.isConnected && !opener.disabled) opener.focus();
}

function updateOrganizationSelectors(targetSelect, organizationId) {
  organizationSelects().forEach((select) => {
    const previousValue = targetSelect && select === targetSelect
      ? String(organizationId)
      : select.value;
    const placeholder = select.options[0]?.textContent || "Выберите организацию";
    const options = organizationOptions();
    select.value = options.some(
      ({ value }) => String(value) === previousValue,
    ) ? previousValue : "";
    fillSelect(select, placeholder, options);
    select.value = Array.from(select.options).some(
      (option) => option.value === previousValue,
    ) ? previousValue : "";
    syncChoices(select);
    if (targetSelect && select === targetSelect) {
      const choices = choiceInstances.get(select);
      if (choices) choices.setChoiceByValue(String(organizationId));
      select.dispatchEvent(new Event("change", { bubbles: true }));
    }
  });
}

function initializeChoices(selects) {
  if (!window.Choices) return;
  selects.forEach((select) => {
    if (choiceInstances.has(select)) return;
    const choices = new window.Choices(select, {
      allowHTML: false,
      appendGroupInSearch: false,
      itemSelectText: "",
      placeholder: select.classList.contains("placeholder-select"),
      placeholderValue: select.options[0]?.textContent || "",
      searchEnabled:
        isOrganizationSelect(select)
        || isDistributionSelect(select)
        || select.multiple
        || select.options.length > 8,
      searchPlaceholderValue: "Поиск…",
      shouldSort: false,
      removeItemButton: select.multiple,
      searchResultLimit: 100,
      renderChoiceLimit: -1,
    });
    choiceInstances.set(select, choices);
    bindOrganizationChoices(select, choices);
  });
}

function initializeDatePickers() {
  if (!window.flatpickr) return;
  window.flatpickr.localize(window.flatpickr.l10ns.ru);
  window.flatpickr("#practice-start-date, #practice-end-date", {
    altInput: true,
    altFormat: "d.m.Y",
    dateFormat: "Y-m-d",
    locale: "ru",
    disableMobile: true,
  });
}

function groupOptions() {
  return data.groups.map((group) => ({ label: group.name, value: group.id }));
}

function organizationOptions() {
  return data.organizations.map((organization) => ({ label: organization.name, value: organization.id }));
}

function supervisorOptions() {
  return data.supervisors.map((supervisor) => ({ label: supervisor.full_name, value: supervisor.id }));
}

function stringOptions(values) {
  return values.map((value) => ({ label: value, value }));
}

function practiceOptions() {
  return data.practices.map((practice) => {
    const group = data.groups.find((item) => item.id === practice.group_id);
    return {
      label: `${practice.type} — ${group?.name || "Группа не найдена"} (${formatDate(practice.start_date)} – ${formatDate(practice.end_date)})`,
      value: practice.id,
    };
  });
}

function formatDate(value) {
  if (!value) return "";
  const [year, month, day] = value.split("-");
  return day && month && year ? `${day}.${month}.${year}` : value;
}

function renderPracticeList() {
  const practices = showingArchivedPractices ? data.archivedPractices : data.practices;
  const list = $("practice-list");
  const rows = practices.map((practice) => {
    const group = data.groups.find((item) => item.id === practice.group_id);
    const item = document.createElement("li");
    item.className = "practice-list-item";

    const details = document.createElement("div");
    details.className = "practice-list-details";
    const title = document.createElement("strong");
    title.textContent = `${practice.type} — ${group?.name || "Группа не найдена"}`;
    const dates = document.createElement("span");
    dates.textContent = `${formatDate(practice.start_date)} – ${formatDate(practice.end_date)}`;
    details.append(title, dates);

    const button = document.createElement("button");
    button.className = showingArchivedPractices
      ? "button secondary"
      : "button secondary practice-archive-button";
    button.type = "button";
    button.textContent = showingArchivedPractices ? "Восстановить" : "В архив";
    button.setAttribute("aria-label", `${button.textContent}: ${title.textContent}`);
    button.addEventListener("click", () =>
      setPracticeArchived(practice, !showingArchivedPractices),
    );
    item.append(details, button);
    return item;
  });
  list.replaceChildren(...rows);
  const empty = $("practice-list-empty");
  empty.hidden = rows.length > 0;
  empty.textContent = showingArchivedPractices
    ? "В архиве пока нет практик."
    : "Практик пока нет. Создайте практику с помощью формы выше.";
  $("practice-tab-active").setAttribute("aria-pressed", String(!showingArchivedPractices));
  $("practice-tab-archived").setAttribute("aria-pressed", String(showingArchivedPractices));
}

async function setPracticeArchived(practice, isArchived) {
  const action = isArchived ? "переместить в архив" : "восстановить из архива";
  const label = `${practice.type} (${formatDate(practice.start_date)} – ${formatDate(practice.end_date)})`;
  if (
    !window.confirm(
      `Вы уверены, что хотите ${action} практику «${label}»? Назначения и отчёты сохранятся.`,
    )
  ) return;
  try {
    await api(`/practices/${practice.id}/archive`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ is_archived: isArchived }),
    });
    showToast(isArchived ? "Практика перемещена в архив." : "Практика восстановлена.");
    await refreshData({ showLoading: false });
  } catch (error) {
    if (error.status !== 401) showToast(friendlyError(error), true);
  }
}

function currentAcademicContext() {
  const now = new Date();
  const month = now.getMonth() + 1;
  const startYear = month >= 7 ? now.getFullYear() : now.getFullYear() - 1;
  const semester = month >= 7 ? "осенний семестр" : "весенний семестр";
  return `Практики ${startYear}/${String(startYear + 1).slice(-2)} · ${semester}`;
}

function greeting() {
  const hour = new Date().getHours();
  if (hour < 12) return "Доброе утро";
  if (hour < 18) return "Добрый день";
  return "Добрый вечер";
}

function updatePracticeSelectors() {
  fillSelect(
    $("practice-group"),
    "Выберите группу",
    data.groups.map((group) => ({ label: group.name, value: group.name })),
  );

  const practices = practiceOptions();
  fillSelect($("document-practice"), "Выберите практику", practices);

  const multiple = $("document-practices");
  const selected = new Set(Array.from(multiple.selectedOptions).map((option) => option.value));
  multiple.replaceChildren(new Option("Все практики", SELECT_ALL_PRACTICES_VALUE));
  practices.forEach(({ label, value }) => {
    const option = new Option(label, value);
    option.selected = selected.has(String(value));
    multiple.add(option);
  });
  const allOption = multiple.options[0];
  allOption.selected = selected.has(SELECT_ALL_PRACTICES_VALUE) || multiple.selectedOptions.length === 0;
  multiple.dataset.allSelected = String(allOption.selected);
  syncChoices(multiple);

  fillSelect($("distribution-group"), "Выберите группу", groupOptions());
  updateDistributionPracticeSelect();
  fillSelect($("review-group-start"), "Выберите группу…", groupOptions());
  fillSelect($("review-group"), "Выберите группу", groupOptions());
  fillSelect($("distribution-bulk-organization"), "Не менять", organizationOptions());
  fillSelect($("distribution-bulk-supervisor"), "Не менять", supervisorOptions());
  fillSelect($("distribution-bulk-payment-type"), "Не менять", stringOptions(PAYMENT_TYPE_OPTIONS));
  updateDocumentPracticeControl();
}

function updateDistributionPracticeSelect(preserve = true) {
  const groupId = Number($("distribution-group").value) || null;
  const practices = groupId ? data.practices.filter((practice) => practice.group_id === groupId) : [];
  fillSelect(
    $("distribution-practice"),
    "Выберите практику",
    practices.map((practice) => ({
      label: `${practice.type} (${formatDate(practice.start_date)} – ${formatDate(practice.end_date)})`,
      value: practice.id,
    })),
    preserve,
  );
}

function renderRoute() {
  const requested = window.location.hash.slice(1) || "overview";
  currentRoute = ROUTES.has(requested) ? requested : "overview";
  if (currentRoute === "overview" && $("overview-error") && !$("overview-error").hidden) {
    $("overview-loading").hidden = true;
  }
  document.querySelectorAll("[data-screen]").forEach((screen) => {
    screen.hidden = screen.dataset.screen !== currentRoute;
  });
  document.querySelectorAll("[data-route]").forEach((link) => {
    if (link.dataset.route === currentRoute) {
      link.setAttribute("aria-current", "page");
    } else {
      link.removeAttribute("aria-current");
    }
  });
  if (currentRoute === "assignments" && !$("app-shell").hidden) {
    refreshDistributionSafely();
  }
  if (currentRoute === "templates" && !$("app-shell").hidden) {
    loadTemplateStatuses().catch(() => {
      showInline("templates-message", "Не удалось загрузить статусы шаблонов.", true);
    });
  }
  window.scrollTo({ top: 0, behavior: "auto" });
}

function navigate(route) {
  if (window.location.hash === `#${route}`) {
    renderRoute();
  } else {
    window.location.hash = route;
  }
}

function renderOverview() {
  if (!data.user) return;
  const greetingPrefix = greeting();
  const userName = data.user.full_name?.trim() || data.user.username;
  const firstName = userName.split(/\s+/)[1] || userName;
  $("overview-greeting").textContent = `${greetingPrefix}, ${firstName}`;
  $("overview-context").textContent = currentAcademicContext();
  $("stat-students").textContent = formatNumber(data.students.length);
  $("stat-practices").textContent = formatNumber(data.practices.length);
  $("stat-organizations").textContent = formatNumber(data.organizations.length);
  $("stat-documents").textContent = formatNumber(documentHistory.filter((item) => item.status === "ready").length);

  let remainingAssignments = 0;
  if (data.practices.length) {
    data.practices.forEach((practice) => {
      const studentsInGroup = data.students.filter((student) => student.group_id === practice.group_id).length;
      const assigned = (data.assignmentsByPractice.get(practice.id) || []).filter((item) => item.organization_id).length;
      remainingAssignments += Math.max(0, studentsInGroup - assigned);
    });
  }
  const allAssigned = data.practices.length > 0 && data.students.length > 0 && remainingAssignments === 0;
  const hasReadyDocument = documentHistory.some((item) => item.status === "ready");
  const today = new Date().toISOString().slice(0, 10);
  const upcoming = data.practices
    .map((practice) => practice.start_date)
    .filter((date) => date && date >= today)
    .sort()[0];
  const steps = [
    { title: "Загрузить список студентов", done: data.students.length > 0, route: "imports", importType: "students", action: "Импортировать студентов", meta: data.students.length ? `${data.students.length} загружено` : "Импорт" },
    { title: "Загрузить организации", done: data.organizations.length > 0, route: "imports", importType: "organizations", action: "Загрузить организации", meta: data.organizations.length ? `${data.organizations.length} загружено` : "Импорт" },
    { title: "Создать практику", done: data.practices.length > 0, route: "practice", action: "Создать практику", meta: "Практики" },
    { title: "Распределить студентов", done: allAssigned, route: "assignments", action: "Перейти к распределению", meta: `${remainingAssignments} осталось${upcoming ? ` · до ${formatDate(upcoming).slice(0, 5)}` : ""}` },
    { title: "Сформировать документ", done: hasReadyDocument, route: "documents", action: "Сформировать документ", meta: "Документы" },
  ];

  const list = $("next-steps-list");
  const items = steps.map((step) => {
    const item = document.createElement("li");
    item.className = `step-item${step.done ? " done" : ""}`;
    const check = document.createElement("span");
    check.className = "step-check";
    check.textContent = "✓";
    check.setAttribute("aria-label", step.done ? "Выполнено" : "Не выполнено");
    const title = document.createElement("span");
    title.className = "step-title";
    title.textContent = step.title;
    const meta = document.createElement("span");
    meta.className = "step-meta";
    meta.textContent = step.meta;
    item.append(check, title, meta);
    return item;
  });
  list.replaceChildren(...items);
  const completed = steps.filter((step) => step.done).length;
  $("overview-progress-label").textContent = `${completed} из ${steps.length} готово`;
  const next = steps.find((step) => !step.done) || steps[steps.length - 1];
  const nextButton = $("overview-next");
  nextButton.textContent = next.action;
  nextButton.dataset.routeTarget = next.route;
  nextButton.dataset.importType = next.importType || "";
}

async function refreshData({ showLoading = true } = {}) {
  if (showLoading) {
    $("overview-loading").hidden = false;
    $("overview-content").hidden = true;
    $("overview-error").hidden = true;
  }
  try {
    const [groups, organizations, supervisors, practices, archivedPractices, students] =
      await Promise.all([
        api("/groups"),
        api("/organizations"),
        api("/supervisors"),
        api("/practices"),
        api("/practices?archived=true"),
        api("/students"),
      ]);
    const assignmentEntries = await Promise.all(
      practices.map(async (practice) => [practice.id, await api(`/assignments/practice/${encodeURIComponent(practice.id)}`)]),
    );
    Object.assign(data, {
      groups,
      organizations,
      supervisors,
      practices,
      archivedPractices,
      students,
    });
    data.assignmentsByPractice = new Map(assignmentEntries);
    updatePracticeSelectors();
    renderPracticeList();
    renderOverview();
    $("overview-loading").hidden = true;
    $("overview-error").hidden = true;
    $("overview-content").hidden = false;
    return data;
  } catch (error) {
    if (error.status === 401) {
      showLogin("Сессия истекла. Войдите снова.");
    }
    if (showLoading && data.user && error.status !== 401) {
      $("overview-loading").hidden = true;
      $("overview-content").hidden = true;
      $("overview-error").hidden = false;
    }
    throw error;
  }
}

function clearDocumentHistory() {
  documentHistory.forEach((item) => {
    if (item.url) URL.revokeObjectURL(item.url);
  });
  documentHistory.length = 0;
  renderDocumentHistory();
}

function showLogin(message = "") {
  distributionRequestId += 1;
  importState.validationId += 1;
  clearDocumentHistory();
  data.user = null;
  $("app-shell").hidden = true;
  if ($("organization-dialog").open) $("organization-dialog").close();
  $("auth-view").hidden = false;
  $("sidebar-username").textContent = "";
  $("auth-form").reset();
  authMode = "login";
  updateAuthForm();
  clearAuthErrors();
  showInline("auth-message", message, Boolean(message));
}

async function showApplication(user) {
  data.user = user;
  $("auth-view").hidden = true;
  $("app-shell").hidden = false;
  $("sidebar-username").textContent = user.username;
  showInline("auth-message");
  renderRoute();
  try {
    await refreshData();
  } catch {
    if (data.user) showInline("auth-message");
  }
}

function updateAuthForm() {
  const registering = authMode === "register";
  $("auth-title").textContent = registering ? "Создание аккаунта" : "Вход в DocFlow";
  $("auth-submit").textContent = registering ? "Зарегистрироваться" : "Войти";
  $("auth-toggle").textContent = registering ? "Уже есть аккаунт? Войти" : "Создать аккаунт";
  $("auth-password").autocomplete = registering ? "new-password" : "current-password";
  $("auth-password-hint").hidden = !registering;
}

function clearAuthErrors() {
  ["username", "password"].forEach((field) => {
    $(`auth-${field}-field`).classList.remove("has-error");
    $(`auth-${field}-error`).hidden = true;
    $(`auth-${field}-error`).textContent = "";
    $(`auth-${field}`).removeAttribute("aria-invalid");
  });
}

function setAuthFieldError(field, message) {
  $(`auth-${field}-field`).classList.add("has-error");
  $(`auth-${field}`).setAttribute("aria-invalid", "true");
  $(`auth-${field}-error`).textContent = message;
  $(`auth-${field}-error`).hidden = false;
}

async function submitAuth(event) {
  event.preventDefault();
  clearAuthErrors();
  showInline("auth-message");
  $("forgot-password-hint").hidden = true;
  const username = $("auth-username").value.trim();
  const password = $("auth-password").value;
  let valid = true;
  if (!username) {
    setAuthFieldError("username", "Введите логин.");
    valid = false;
  }
  if (password.length < 8) {
    setAuthFieldError("password", "Пароль должен содержать минимум 8 символов.");
    valid = false;
  }
  if (!valid) return;

  const button = $("auth-submit");
  const originalButtonText = button.textContent;
  setButtonBusy(button, true, authMode === "login" ? "Входим…" : "Создаём…");
  try {
    const user = await api(`/auth/${authMode}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    });
    await showApplication(user);
  } catch (error) {
    if (error.status === 401) setAuthFieldError("password", "Проверьте логин и пароль.");
    showInline("auth-message", friendlyError(error, "auth"), true);
  } finally {
    setButtonBusy(button, false);
    button.textContent = originalButtonText;
  }
}

function createSelectCell(name, placeholder, options, selectedValue) {
  const cell = document.createElement("td");
  const select = document.createElement("select");
  select.name = name;
  select.classList.add("assignment-placeholder");
  fillSelect(select, placeholder, options, false);
  if (selectedValue) {
    const selectedOption = Array.from(select.options).find((option) => option.value === selectedValue);
    if (selectedOption) {
      selectedOption.selected = true;
      selectedOption.setAttribute("selected", "");
    }
  }
  select.addEventListener("change", () => {
    updateRowStatus(select.closest("tr"));
    updateDistributionCount();
  });
  cell.append(select);
  return cell;
}

function updateRowStatus(row) {
  const assigned = Boolean(row.querySelector('[name="organization_id"]').value);
  const badge = row.querySelector(".status-badge");
  badge.className = `status-badge ${assigned ? "success" : "neutral"}`;
  badge.textContent = assigned ? "Назначена" : "Не назначена";
}

function renderDistributionTable(students, assignmentsByStudent) {
  const rows = students.map((student) => {
    const assignment = assignmentsByStudent.get(student.id);
    const row = document.createElement("tr");
    row.dataset.studentId = String(student.id);
    const nameCell = document.createElement("th");
    nameCell.scope = "row";
    nameCell.textContent = student.full_name;
    row.append(nameCell);
    const formCell = document.createElement("td");
    formCell.textContent = student.type_of_study || "—";
    row.append(
      createSelectCell("organization_id", "Выберите организацию", organizationOptions(), assignment ? String(assignment.organization_id) : ""),
      createSelectCell("supervisor_id", "Без руководителя", supervisorOptions(), assignment?.supervisor_id ? String(assignment.supervisor_id) : ""),
      formCell,
      createSelectCell("payment_type", "Выберите оплату", stringOptions(PAYMENT_TYPE_OPTIONS), assignment?.payment_type || ""),
    );
    const statusCell = document.createElement("td");
    const badge = document.createElement("span");
    badge.className = "status-badge neutral";
    badge.textContent = "Не назначена";
    statusCell.append(badge);
    row.append(statusCell);
    updateRowStatus(row);
    return row;
  });
  $("distribution-body").replaceChildren(...rows);
  initializeChoices(Array.from($("distribution-body").querySelectorAll("select")));
  updateDistributionCount();
}

function updateDistributionCount() {
  const rows = Array.from($("distribution-body").rows);
  const assigned = rows.filter((row) => row.querySelector('[name="organization_id"]').value).length;
  $("distribution-count").textContent = `Назначено ${assigned} из ${rows.length} ${plural(rows.length, ["студента", "студентов", "студентов"])}`;
}

function showDistributionMessage(text = "", isError = false, retryAction = "", isSuccess = false) {
  const container = $("distribution-message");
  container.hidden = !text;
  container.classList.toggle("error-state", isError);
  container.classList.toggle("success-state", isSuccess);
  container.setAttribute("role", isError ? "alert" : "status");
  container.querySelector("p").textContent = text;
  const retry = $("distribution-retry");
  retry.hidden = !retryAction;
  retry.dataset.action = retryAction;
}

function setDistributionEmpty(title, text, actionText = "", actionRoute = "") {
  const empty = $("distribution-empty");
  empty.hidden = false;
  empty.querySelector("h2").textContent = title;
  empty.querySelector("p").textContent = text;
  const action = $("distribution-empty-action");
  action.textContent = actionText;
  action.href = actionRoute ? `#${actionRoute}` : "#assignments";
  action.hidden = !actionText;
  $("distribution-retry").hidden = true;
  $("distribution-workspace").hidden = true;
}

async function refreshDistribution() {
  const groupId = $("distribution-group").value;
  const practiceId = $("distribution-practice").value;
  const requestId = ++distributionRequestId;
  $("distribution-loading").hidden = true;
  showDistributionMessage();

  if (!groupId || !practiceId) {
    $("distribution-empty").hidden = false;
    setDistributionEmpty(
      groupId ? "Выберите практику" : "Выберите группу и практику",
      groupId ? "Практика нужна, чтобы загрузить сохранённые назначения." : "Здесь появится таблица студентов и их назначений.",
      data.groups.length ? (data.practices.length ? "" : "Создать практику") : "Перейти к импорту",
      data.groups.length ? "practice" : "imports",
    );
    return;
  }
  if (!data.groups.length || !data.practices.length) {
    $("distribution-empty").hidden = false;
    setDistributionEmpty("Нет практик для распределения", "Сначала загрузите студентов, создайте практику и укажите организацию.", "Создать практику", "practice");
    return;
  }
  const practice = data.practices.find((item) => item.id === Number(practiceId));
  if (!practice || practice.group_id !== Number(groupId)) {
    $("distribution-empty").hidden = false;
    setDistributionEmpty("Выберите практику этой группы", "Список практик обновился. Выберите практику ещё раз.");
    return;
  }
  if (!data.students.length) {
    $("distribution-empty").hidden = false;
    setDistributionEmpty("Нет студентов", "Загрузите список студентов, чтобы начать распределение.", "Перейти к импорту", "imports");
    return;
  }
  const studentsInGroup = data.students.filter((student) => student.group_id === Number(groupId));
  if (!studentsInGroup.length) {
    $("distribution-empty").hidden = false;
    setDistributionEmpty("В группе нет студентов", "Загрузите список студентов этой группы.", "Перейти к импорту", "imports");
    return;
  }
  if (!data.organizations.length) {
    $("distribution-empty").hidden = false;
    setDistributionEmpty("Нет организаций", "Сначала загрузите список организаций.", "Перейти к импорту", "imports");
    return;
  }

  $("distribution-empty").hidden = true;
  showDistributionMessage();
  $("distribution-workspace").hidden = true;
  $("distribution-loading").hidden = false;
  $("distribution-retry").hidden = true;
  try {
    const [students, assignments] = await Promise.all([
      api(`/students?group_id=${encodeURIComponent(groupId)}`),
      api(`/assignments/practice/${encodeURIComponent(practiceId)}`),
    ]);
    if (requestId !== distributionRequestId) return;
    $("distribution-empty").hidden = true;
    data.assignmentsByPractice.set(Number(practiceId), assignments);
    renderDistributionTable(students, new Map(assignments.map((assignment) => [assignment.student_id, assignment])));
    $("distribution-loading").hidden = true;
    $("distribution-workspace").hidden = false;
  } catch (error) {
    if (requestId !== distributionRequestId) return;
    $("distribution-loading").hidden = true;
    $("distribution-empty").hidden = true;
    $("distribution-workspace").hidden = true;
    showDistributionMessage(friendlyError(error, "assignments"), true, "load");
  }
}

function refreshDistributionSafely() {
  refreshDistribution().catch((error) => {
    if (error.status === 401) return;
    showDistributionMessage(friendlyError(error, "assignments"), true, "load");
  });
}

function applyBulkToAllRows() {
  const fields = ["organization_id", "supervisor_id", "payment_type"];
  const bulkValues = Object.fromEntries(fields.map((field) => [field, $(`distribution-bulk-${field === "organization_id" ? "organization" : field === "supervisor_id" ? "supervisor" : "payment-type"}`).value]));
  document.querySelectorAll("#distribution-body tr").forEach((row) => {
    fields.forEach((field) => {
      const value = bulkValues[field];
      if (!value) return;
      const select = row.querySelector(`[name="${field}"]`);
      const choices = choiceInstances.get(select);
      if (choices) choices.setChoiceByValue(value);
      else select.value = value;
    });
    updateRowStatus(row);
  });
  updateDistributionCount();
  showToast("Значения применены ко всем строкам.");
}

function distributionRowPayload(row, practiceId) {
  const readValue = (field) => row.querySelector(`[name="${field}"]`).value.trim();
  const organizationId = readValue("organization_id");
  if (!organizationId) return null;
  const payload = {
    student_id: Number(row.dataset.studentId),
    practice_id: Number(practiceId),
    organization_id: Number(organizationId),
  };
  const supervisorId = readValue("supervisor_id");
  if (supervisorId) payload.supervisor_id = Number(supervisorId);
  ["payment_type"].forEach((field) => {
    const value = readValue(field);
    if (value) payload[field] = value;
  });
  return payload;
}

async function submitDistribution(event) {
  event.preventDefault();
  const practiceId = $("distribution-practice").value;
  if (!practiceId) {
    showDistributionMessage("Сначала выберите практику.", true);
    return;
  }
  const rows = Array.from(document.querySelectorAll("#distribution-body tr"));
  const payloads = rows.map((row) => distributionRowPayload(row, practiceId)).filter(Boolean);
  if (!payloads.length) {
    showDistributionMessage("Укажите организацию хотя бы для одного студента.", true);
    return;
  }

  const button = $("distribution-submit");
  setButtonBusy(button, true, "Сохранение…");
  showDistributionMessage();
  try {
    let savedCount = 0;
    let failedCount = 0;
    for (const payload of payloads) {
      try {
        await api("/assignments/", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        savedCount += 1;
      } catch (error) {
        if (error.status === 401) throw error;
        failedCount += 1;
      }
    }
    const skippedCount = rows.length - payloads.length;
    if (!failedCount) {
      const skippedNote = skippedCount ? ` Без организации: ${skippedCount}.` : "";
      $("distribution-workspace").hidden = true;
      showDistributionMessage(`Распределение успешно сохранено. Назначено студентов: ${savedCount}.${skippedNote}`, false, "", true);
      showToast("Распределение сохранено.");
      refreshOverviewInBackground();
    } else {
      showDistributionMessage(`Сохранено: ${savedCount}. Не удалось сохранить: ${failedCount}. Повторите сохранение.`, true, "save");
    }
  } catch (error) {
    if (error.status === 401) return;
    showDistributionMessage(friendlyError(error, "assignments"), true, "save");
  } finally {
    setButtonBusy(button, false);
  }
}

function refreshOverviewInBackground() {
  refreshData({ showLoading: false }).then(renderOverview).catch(() => {});
}

function setReviewStep(step) {
  const tableStep = step === "table";
  $("review-setup").hidden = tableStep;
  $("review-workspace").hidden = !tableStep;
  $("review-back").hidden = !tableStep;
  $("review-description").textContent = tableStep ? REVIEW_DESCRIPTION_TABLE : REVIEW_DESCRIPTION_SETUP;
  showInline("review-message");
}

function renderReviewTable(students) {
  const rows = students.map((student) => {
    const row = document.createElement("tr");
    row.dataset.studentId = String(student.id);
    const nameCell = document.createElement("th");
    nameCell.scope = "row";
    nameCell.textContent = student.full_name;
    row.append(nameCell);
    const formCell = document.createElement("td");
    formCell.textContent = student.type_of_study || "—";
    row.append(formCell);
    const gradeCell = document.createElement("td");
    const select = document.createElement("select");
    select.name = "grade";
    select.setAttribute("aria-label", `Оценка: ${student.full_name}`);
    const currentGrade = student.grade == null ? "" : String(student.grade);
    GRADE_OPTIONS.forEach(({ label, value }) => {
      const option = new Option(label, value);
      if (value === currentGrade) {
        option.selected = true;
        option.setAttribute("selected", "");
      }
      select.add(option);
    });
    gradeCell.append(select);
    row.append(gradeCell);
    const recordCell = document.createElement("td");
    recordCell.textContent = student.record_book;
    row.append(recordCell);
    return row;
  });
  $("review-body").replaceChildren(...rows);
  initializeChoices(Array.from($("review-body").querySelectorAll("select")));
}

async function loadReviewStudents() {
  const groupId = $("review-group").value;
  if (!groupId) {
    showInline("review-message", "Выберите группу.", true);
    return;
  }
  const requestId = ++reviewRequestId;
  $("review-form").hidden = true;
  $("review-loading").hidden = false;
  showInline("review-message");
  try {
    const students = await api(`/students?group_id=${encodeURIComponent(groupId)}`);
    if (requestId !== reviewRequestId) return;
    $("review-loading").hidden = true;
    if (!students.length) {
      showInline("review-message", "В выбранной группе нет студентов. Загрузите список на вкладке «Импорт».", true);
      return;
    }
    renderReviewTable(students);
    $("review-form").hidden = false;
  } catch (error) {
    if (requestId !== reviewRequestId || error.status === 401) return;
    $("review-loading").hidden = true;
    showInline("review-message", friendlyError(error), true);
  }
}

function startReview() {
  const groupId = $("review-group-start").value;
  if (!groupId) {
    showInline("review-message", "Выберите учебную группу.", true);
    return;
  }
  const select = $("review-group");
  const option = Array.from(select.options).find((item) => item.value === groupId);
  if (option) {
    option.selected = true;
    option.setAttribute("selected", "");
  }
  syncChoices(select, false);
  setReviewStep("table");
  loadReviewStudents();
}

async function submitReview(event) {
  event.preventDefault();
  const rows = Array.from($("review-body").rows);
  if (!rows.length) return;
  const payload = rows.map((row) => {
    const value = row.querySelector('[name="grade"]').value;
    return { id: Number(row.dataset.studentId), grade: value === "" ? null : Number(value) };
  });

  const button = $("review-submit");
  setButtonBusy(button, true, "Сохранение…");
  showInline("review-message");
  try {
    const updated = await api("/students/grades", {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const gradesById = new Map(updated.map((student) => [student.id, student.grade]));
    data.students.forEach((student) => {
      if (gradesById.has(student.id)) student.grade = gradesById.get(student.id);
    });
    showToast("Данные студентов сохранены.");
    navigate("documents");
  } catch (error) {
    if (error.status === 401) return;
    showInline("review-message", friendlyError(error), true);
  } finally {
    setButtonBusy(button, false);
  }
}

async function submitPracticeForm(form, endpoint, messageId, successMessage) {
  let valid = true;
  form.querySelectorAll("[aria-invalid='true']").forEach((field) => {
    field.removeAttribute("aria-invalid");
    field.closest(".field")?.classList.remove("has-error");
    const error = $(`${field.id}-error`);
    if (error) error.hidden = true;
  });
  form.querySelectorAll("[required]").forEach((field) => {
    if (String(field.value).trim()) return;
    field.setAttribute("aria-invalid", "true");
    field.closest(".field")?.classList.add("has-error");
    $(`${field.id}-error`).textContent = "Заполните это поле.";
    $(`${field.id}-error`).hidden = false;
    valid = false;
  });
  if (!valid) return;

  if (form.id === "practice-form") {
    const start = $("practice-start-date").value;
    const end = $("practice-end-date").value;
    if (start && end && end < start) {
      const field = $("practice-end-date");
      field.setAttribute("aria-invalid", "true");
      field.closest(".field")?.classList.add("has-error");
      $("practice-end-date-error").textContent = "Дата окончания не может быть раньше даты начала.";
      $("practice-end-date-error").hidden = false;
      (field._flatpickr?.altInput || field).focus();
      return;
    }
  }

  const payload = Object.fromEntries(new FormData(form));
  const button = form.querySelector('button[type="submit"]');
  const retryButton = $(`${form.id.replace("-form", "")}-retry`);
  setButtonBusy(button, true, "Сохранение…");
  if (retryButton) retryButton.hidden = true;
  showInline(messageId);
  try {
    await api(endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    form.reset();
    form.querySelectorAll("[id$='-error']").forEach((error) => { error.hidden = true; });
    showInline(messageId, successMessage);
    showToast(successMessage);
    await refreshData({ showLoading: false });
  } catch (error) {
    if (error.status === 401) {
      showLogin("Сессия истекла. Войдите снова.");
      return;
    }
    if (error.status === 404 && form.id === "practice-form") {
      $("practice-group").setAttribute("aria-invalid", "true");
      $("practice-group-error").textContent = "Группа не найдена. Обновите список групп и выберите её снова.";
      $("practice-group-error").hidden = false;
      $("practice-group").focus();
    } else {
      showInline(messageId, friendlyError(error, "practice"), true);
      if (retryButton) retryButton.hidden = false;
    }
  } finally {
    setButtonBusy(button, false);
  }
}

function formatFileSize(bytes) {
  if (bytes < 1024) return `${bytes} Б`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} КБ`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} МБ`;
}

function resetImport({ keepMessage = false } = {}) {
  importState.validationId += 1;
  importState.file = null;
  importState.uploadFile = null;
  importState.result = null;
  importState.validating = false;
  importState.uploading = false;
  $("import-form").reset();
  $("import-file-row").hidden = true;
  $("import-validation-loading").hidden = true;
  $("import-progress").hidden = true;
  $("import-report").hidden = true;
  $("import-errors").replaceChildren();
  $("import-submit").disabled = true;
  $("import-submit").textContent = "Импортировать записи";
  $("import-file").value = "";
  if (!keepMessage) showInline("import-message");
}

function updateImportType(type) {
  resetImport();
  importState.type = type;
  $("import-add-organization").hidden = type !== "organizations";
  const typeInput = document.querySelector(`input[name="import-type"][value="${type}"]`);
  if (typeInput) typeInput.checked = true;
  const config = IMPORT_CONFIG[type];
  $("import-file").accept = config.extension;
  $("import-requirements").textContent = config.requirements;
}

function importError(message, row = null) {
  return { row, message };
}

const STUDENT_GROUP_PATTERN = /(?<![\w-])([А-ЯЁA-Z0-9]+-\d{2}-\d{2})(?![\w-])/i;
const STUDENT_COLUMN_ALIASES = {
  studentName: [
    "Фамилия, имя, отчество",
    "ФИО",
    "Фамилия Имя Отчество",
    "ФИО обучающегося",
    "Обучающийся",
    "Студент",
  ],
  recordBook: [
    "Номер зачетки",
    "Номер зачётки",
    "Номер зачетной книжки",
    "Номер зачётной книжки",
    "Зачетная книжка",
    "№ зачетки",
  ],
};

const STUDENT_COLUMN_RULES = {
  studentName: (tokens) =>
    tokens.has("фио") ||
    [...tokens].some((token) =>
      ["фамил", "студент", "обучающ", "учащ"].some((prefix) => token.startsWith(prefix))
    ) ||
    (tokens.has("имя") && tokens.has("отчество")),
  recordBook: (tokens) =>
    [...tokens].some((token) =>
      ["зачетк", "зачетн", "книжк"].some((prefix) => token.startsWith(prefix))
    ) ||
    (tokens.has("зачет") && tokens.has("номер")),
};

function normalizeHeader(value) {
  return String(value).trim().toLowerCase().replaceAll("ё", "е").replace(/[^\p{L}\p{N}_]+/gu, " ").trim();
}

function scoreHeaderCell(value, field) {
  const normalized = normalizeHeader(value);
  if (!normalized) return 0;
  if (STUDENT_COLUMN_ALIASES[field].some((alias) => normalized === normalizeHeader(alias))) return 100;
  if (STUDENT_COLUMN_RULES[field](new Set(normalized.split(" ")))) return 10;
  return 0;
}

function findBestColumn(row, field) {
  let bestIndex = -1;
  let bestScore = 0;
  for (let index = 0; index < row.length; index += 1) {
    const value = row[index];
    if (value === null || value === undefined || String(value).trim() === "") continue;
    const score = scoreHeaderCell(value, field);
    if (score > bestScore) {
      bestIndex = index;
      bestScore = score;
    }
  }
  return bestIndex;
}

function parseRecordBookValue(value) {
  if (value === null || value === undefined || typeof value === "boolean") return null;
  if (typeof value === "number") return Number.isInteger(value) && value > 0 ? value : null;
  const text = String(value).trim();
  if (!text) return null;
  const compact = text.replace(/\s+/g, "");
  const plain = compact.match(/^(\d+)(?:\.0+)?$/);
  const digits = plain ? plain[1] : compact.replace(/\D/g, "");
  if (!digits) return null;
  const number = Number(digits);
  return number > 0 ? number : null;
}

async function validateStudentsFile(file) {
  if (!window.XLSX) {
    return { count: 0, errors: [importError("Библиотека проверки XLSX не загрузилась. Проверьте соединение и обновите страницу.")] };
  }
  const workbook = window.XLSX.read(await file.arrayBuffer(), { type: "array", cellDates: false });
  const sheetName = workbook.SheetNames[0];
  if (!sheetName) return { count: 0, errors: [importError("В Excel-файле нет листов.")] };
  const rows = window.XLSX.utils.sheet_to_json(workbook.Sheets[sheetName], { header: 1, defval: null, raw: true });

  let headerIndex = -1;
  let nameColumn = -1;
  let recordBookColumn = -1;
  for (let index = 0; index < rows.length; index += 1) {
    const currentName = findBestColumn(rows[index], "studentName");
    const currentRecordBook = findBestColumn(rows[index], "recordBook");
    if (currentName >= 0 && currentRecordBook >= 0) {
      headerIndex = index;
      nameColumn = currentName;
      recordBookColumn = currentRecordBook;
      break;
    }
  }

  // Ищем код группы в строках рядом с заголовком, затем по всему листу
  let group = "";
  const preferredRows = headerIndex >= 0
    ? Array.from({ length: Math.min(4, headerIndex + 1) }, (_, offset) => headerIndex - offset)
    : [];
  const rowOrder = [
    ...preferredRows,
    ...rows.map((_, index) => index).filter((index) => !preferredRows.includes(index)),
  ];
  for (const rowIndex of rowOrder) {
    for (const value of rows[rowIndex]) {
      if (value === null || value === undefined) continue;
      const match = String(value).match(STUDENT_GROUP_PATTERN);
      if (match) {
        group = match[1];
        break;
      }
    }
    if (group) break;
  }

  const errors = [];
  if (!group) errors.push(importError("Не удалось определить группу из заголовка Excel."));
  if (headerIndex < 0) errors.push(importError("Не найдены колонки с ФИО и номером зачётки."));
  if (errors.length) return { count: 0, errors };

  // Строки с проблемами пропускаем: сервер импортирует корректные записи
  // и вернёт список пропущенных
  const records = [];
  const seen = new Map();
  for (let index = headerIndex + 1; index < rows.length; index += 1) {
    const fullNameValue = rows[index][nameColumn];
    const recordBookValue = rows[index][recordBookColumn];
    const emptyName = fullNameValue === null || fullNameValue === undefined || String(fullNameValue).trim() === "";
    const emptyRecordBook = recordBookValue === null || recordBookValue === undefined || String(recordBookValue).trim() === "";
    if (emptyName && emptyRecordBook) continue;
    const rowNumber = index + 1;
    const recordBook = parseRecordBookValue(recordBookValue);
    if (emptyName || recordBook === null) continue;
    if (seen.has(recordBook)) continue;
    seen.set(recordBook, rowNumber);
    records.push({ row: rowNumber, fullName: String(fullNameValue).trim(), recordBook });
  }
  if (!records.length) errors.push(importError("В Excel-файле не найдены записи студентов."));
  return { count: records.length, errors };
}

function encodeCp1251(text) {
  const punctuation = new Map([
    [0x0401, 0xa8], [0x0451, 0xb8], [0x2013, 0x96], [0x2014, 0x97],
    [0x2018, 0x91], [0x2019, 0x92], [0x201a, 0x82], [0x201c, 0x93],
    [0x201d, 0x94], [0x201e, 0x84], [0x2020, 0x86], [0x2021, 0x87],
    [0x2022, 0x95], [0x2026, 0x85], [0x2030, 0x89], [0x2039, 0x8b],
    [0x203a, 0x9b], [0x20ac, 0x88], [0x2116, 0xb9], [0x2122, 0x99],
    [0x00a0, 0xa0], [0x00ad, 0xad], [0x00ab, 0xab], [0x00bb, 0xbb],
  ]);
  const bytes = [];
  for (const character of text) {
    const code = character.codePointAt(0);
    if (code <= 0x7f) bytes.push(code);
    else if (code >= 0x0410 && code <= 0x042f) bytes.push(code - 0x0410 + 0xc0);
    else if (code >= 0x0430 && code <= 0x044f) bytes.push(code - 0x0430 + 0xe0);
    else if (punctuation.has(code)) bytes.push(punctuation.get(code));
    else throw new Error(`Символ «${character}» не поддерживается в cp1251.`);
  }
  return new Uint8Array(bytes);
}

async function validateOrganizationsFile(file) {
  const buffer = await file.arrayBuffer();
  let encoding = "utf-8";
  let text;
  try {
    text = new TextDecoder("utf-8", { fatal: true }).decode(buffer);
  } catch {
    encoding = "cp1251";
    text = new TextDecoder("windows-1251").decode(buffer);
  }
  text = text.replace(/^\uFEFF/, "");
  const errors = [];
  const count = text.split(/\r?\n/).filter((line) => line.trim()).length;
  if (!count) errors.push(importError("В TXT-файле не найдены организации."));
  let uploadFile = file;
  if (encoding === "utf-8" && !errors.length) {
    try {
      uploadFile = new File([encodeCp1251(text)], file.name, { type: "text/plain" });
    } catch (error) {
      errors.push(importError(error.message));
      count = 0;
    }
  }
  return { count, errors, uploadFile, encoding };
}

async function validateImportFile(file, type) {
  if (type === "students") return validateStudentsFile(file);
  if (type === "organizations") return validateOrganizationsFile(file);
  return { count: 1, errors: [] };
}

function renderImportReport() {
  const result = importState.result;
  if (!result) {
    $("import-report").hidden = true;
    return;
  }
  const report = $("import-report");
  report.hidden = false;
  report.classList.toggle("has-errors", result.errors.length > 0);
  const isGradesheet = importState.type === "gradesheets";
  const countLabel = `${result.count} ${plural(result.count, ["запись", "записи", "записей"])}`;
  $("import-report-summary").textContent = result.errors.length
    ? `Найдено ${result.errors.length} ${plural(result.errors.length, ["ошибка", "ошибки", "ошибок"])}. Корректных записей: ${countLabel}. Исправьте файл и загрузите его снова: импорт выполняется целиком.`
    : isGradesheet
      ? "Ведомость будет проверена сервером при импорте."
      : `Проверено: ${countLabel}. Файл готов к импорту.`;
  const items = result.errors.map((error) => {
    const item = document.createElement("li");
    item.textContent = `${error.row ? `Строка ${error.row} · ` : ""}${error.message}`;
    return item;
  });
  $("import-errors").replaceChildren(...items);
  const downloadReport = $("import-download-report");
  downloadReport.hidden = result.errors.length === 0;
  const submit = $("import-submit");
  submit.disabled = importState.validating || importState.uploading || (!isGradesheet && result.count === 0) || result.errors.length > 0;
  submit.textContent = isGradesheet
    ? "Импортировать ведомость"
    : result.count
      ? `Импортировать ${result.count} ${plural(result.count, ["запись", "записи", "записей"])}`
      : "Импортировать записи";
}

async function handleImportFile(file) {
  resetImport();
  if (!file) return;
  importState.file = file;
  importState.uploadFile = file;
  $("import-file-name").textContent = file.name;
  $("import-file-size").textContent = `${formatFileSize(file.size)} · ${IMPORT_CONFIG[importState.type].extension.slice(1).toUpperCase()}`;
  $("import-file-row").hidden = false;
  const validationId = ++importState.validationId;
  const config = IMPORT_CONFIG[importState.type];
  const errors = [];
  if (!file.name.toLowerCase().endsWith(config.extension)) errors.push(importError(`Ожидается файл ${config.extension}.`));
  if (file.size === 0) errors.push(importError("Файл пуст."));
  if (file.size > MAX_IMPORT_SIZE) errors.push(importError("Размер файла превышает 5 МБ."));
  if (errors.length) {
    importState.result = { count: 0, errors };
    renderImportReport();
    return;
  }

  if (importState.type === "gradesheets") {
    importState.result = { count: 1, errors: [] };
    renderImportReport();
    return;
  }

  importState.validating = true;
  $("import-validation-loading").hidden = false;
  $("import-submit").disabled = true;
  try {
    const result = await validateImportFile(file, importState.type);
    if (validationId !== importState.validationId) return;
    importState.result = result;
    importState.uploadFile = result.uploadFile || file;
  } catch (error) {
    if (validationId !== importState.validationId) return;
    console.error("Import validation failed", error);
    importState.result = { count: 0, errors: [importError("Не удалось прочитать файл. Проверьте формат и содержимое.")] };
  } finally {
    if (validationId === importState.validationId) {
      importState.validating = false;
      $("import-validation-loading").hidden = true;
      renderImportReport();
    }
  }
}

function downloadImportReport() {
  const result = importState.result;
  if (!result || !importState.file) return;
  const lines = [
    `DocFlow · отчёт проверки ${importState.file.name}`,
    `Валидных записей: ${result.count}`,
    `Ошибок: ${result.errors.length}`,
    "",
    ...result.errors.map((error) => `${error.row ? `Строка ${error.row}: ` : ""}${error.message}`),
  ];
  const url = URL.createObjectURL(new Blob([lines.join("\n")], { type: "text/plain;charset=utf-8" }));
  triggerDownload(url, `${importState.file.name}.report.txt`);
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function uploadImport(endpoint, file) {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    const formData = new FormData();
    formData.append("file", file, file.name);
    request.open("POST", endpoint);
    request.withCredentials = true;
    request.upload.addEventListener("progress", (event) => {
      if (!event.lengthComputable) return;
      const percent = Math.round((event.loaded / event.total) * 100);
      $("import-progress-bar").value = percent;
      $("import-progress-value").textContent = `${percent}%`;
      if (percent === 100) {
        $("import-progress-label").textContent = "Обработка на сервере";
        $("import-progress-value").textContent = "";
        $("import-progress-bar").removeAttribute("value");
      }
    });
    request.addEventListener("load", () => {
      let body = null;
      try {
        body = request.responseText ? JSON.parse(request.responseText) : null;
      } catch {
        body = null;
      }
      if (request.status >= 200 && request.status < 300) resolve(body);
      else reject(new ApiError(request.status, typeof body?.detail === "string" ? body.detail : ""));
    });
    request.addEventListener("error", () => reject(new ApiError(0)));
    request.addEventListener("abort", () => reject(new ApiError(0)));
    request.send(formData);
  });
}

async function submitImport(event) {
  event.preventDefault();
  const result = importState.result;
  const isGradesheet = importState.type === "gradesheets";
  if (!result || result.errors.length || (!isGradesheet && !result.count) || importState.validating || importState.uploading) return;
  importState.uploading = true;
  const button = $("import-submit");
  button.disabled = true;
  button.textContent = "Импорт…";
  showInline("import-message");
  $("import-progress").hidden = false;
  $("import-progress-label").textContent = "Загрузка файла";
  $("import-progress-value").textContent = "0%";
  const progress = $("import-progress-bar");
  progress.max = 100;
  progress.value = 0;
  try {
    const response = await uploadImport(IMPORT_CONFIG[importState.type].endpoint, importState.uploadFile);
    const warningCount = Array.isArray(response?.errors) ? response.errors.length : 0;
    const message = (isGradesheet
      ? `Обновлено оценок: ${response.created}.`
      : `Создано: ${response.created}, пропущено: ${response.skipped}.`)
      + (warningCount ? ` Внимание: сервер пропустил ${warningCount} проблемных записей.` : "");
    resetImport({ keepMessage: true });
    showInline("import-message", message);
    showToast(isGradesheet ? "Оценки обновлены." : "Импорт завершён.");
    await refreshData({ showLoading: false });
  } catch (error) {
    if (error.status === 401) {
      showLogin("Сессия истекла. Войдите снова.");
    } else {
      showInline("import-message", friendlyError(error, "import"), true);
    }
  } finally {
    importState.uploading = false;
    $("import-progress").hidden = true;
    renderImportReport();
  }
}

function updateDocumentPracticeControl() {
  const type = new FormData($("document-form")).get("document_type") || "directions";
  const single = type === "directions";
  const multiple = $("document-practices");
  $("document-single-practice").hidden = !single;
  $("document-multiple-practices").hidden = single;
  $("document-practice").required = single;
  if (!single && multiple.selectedOptions.length === 0) {
    multiple.options[0].selected = true;
  }
  multiple.dataset.allSelected = String(multiple.options[0]?.selected ?? false);
  syncChoices(multiple);
}

function handleDocumentMultiSelect() {
  const select = $("document-practices");
  const options = Array.from(select.options);
  const all = options[0];
  if (!all) return;
  const choices = choiceInstances.get(select);
  const wasAllSelected = select.dataset.allSelected === "true";

  if (all.selected && !wasAllSelected) {
    if (choices) {
      options.slice(1).forEach((option) => choices.removeActiveItemsByValue(option.value));
    } else {
      options.slice(1).forEach((option) => { option.selected = false; });
    }
  } else if (all.selected && wasAllSelected && select.selectedOptions.length > 1) {
    if (choices) {
      choices.removeActiveItemsByValue(all.value);
    } else {
      all.selected = false;
    }
  }

  if (!select.selectedOptions.length) {
    if (choices) {
      choices.setChoiceByValue(all.value);
    } else {
      all.selected = true;
    }
  }

  select.dataset.allSelected = String(all.selected);
}

function renderDocumentHistory() {
  const list = $("document-history");
  const items = documentHistory.map((entry) => {
    const item = document.createElement("li");
    item.className = `document-item${entry.status === "error" ? " has-error" : ""}`;
    item.classList.toggle("has-error", entry.status === "error");
    item.dataset.documentId = String(entry.id);
    const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    icon.setAttribute("class", "icon");
    icon.setAttribute("aria-hidden", "true");
    const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
    use.setAttribute("href", "#icon-document");
    icon.append(use);
    const info = document.createElement("div");
    info.className = "document-info";
    const name = document.createElement("strong");
    name.textContent = entry.status === "error" ? DOCUMENT_CONFIG[entry.type].filename : entry.filename;
    const meta = document.createElement("span");
    meta.className = "meta-label";
    meta.textContent = `${DOCUMENT_CONFIG[entry.type].label} · ${entry.createdAt}`;
    info.append(name, meta);
    if (entry.status === "error" && entry.error) {
      const error = document.createElement("span");
      error.className = "document-error";
      error.textContent = entry.error;
      info.append(error);
    }
    const badge = document.createElement("span");
    const statusClass = entry.status === "ready" ? "success" : entry.status === "pending" ? "pending" : "error";
    const statusText = entry.status === "ready" ? "Готово" : entry.status === "pending" ? "Формируется" : "Ошибка";
    badge.className = `status-badge ${statusClass}`;
    badge.textContent = statusText;
    item.append(icon, info, badge);
    if (entry.status === "ready") {
      const download = document.createElement("button");
      download.type = "button";
      download.className = "button tertiary";
      download.textContent = "Скачать";
      download.addEventListener("click", () => triggerDownload(entry.url, entry.filename));
      item.append(download);
    } else if (entry.status === "error") {
      const retry = document.createElement("button");
      retry.type = "button";
      retry.className = "button secondary";
      retry.textContent = "Повторить";
      retry.addEventListener("click", () => generateDocument(entry));
      item.append(retry);
    } else {
      const progress = document.createElement("progress");
      progress.className = "document-progress";
      progress.setAttribute("aria-label", "Формирование документа");
      item.append(progress);
    }
    return item;
  });
  list.replaceChildren(...items);
  $("document-history-empty").hidden = documentHistory.length > 0;
  $("document-history-count").textContent = `${documentHistory.length} ${plural(documentHistory.length, ["файл", "файла", "файлов"])}`;
  if (data.user) renderOverview();
}

function triggerDownload(url, filename) {
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
}

function documentFilename(contentDisposition, fallback) {
  if (!contentDisposition) return fallback;
  const encoded = contentDisposition.match(/filename\*=UTF-8''([^;]+)/i);
  if (encoded) {
    try {
      return decodeURIComponent(encoded[1].trim().replace(/^"|"$/g, ""));
    } catch {
      return fallback;
    }
  }
  const filename = contentDisposition.match(/filename="?([^";]+)"?/i);
  return filename ? filename[1].trim() : fallback;
}

function documentRequest(type) {
  const config = DOCUMENT_CONFIG[type];
  const query = new URLSearchParams();
  if (type === "directions") {
    const practiceId = $("document-practice").value;
    if (!practiceId) return null;
    query.set("practice_id", practiceId);
  } else {
    Array.from($("document-practices").selectedOptions).forEach((option) => {
      if (option.value !== SELECT_ALL_PRACTICES_VALUE) query.append("practice_ids", option.value);
    });
  }
  const queryString = query.toString();
  return `${config.endpoint}${queryString ? `?${queryString}` : ""}`;
}

async function generateDocument(entry) {
  if (entry.status === "pending") return;
  entry.status = "pending";
  entry.filename = DOCUMENT_CONFIG[entry.type].filename;
  entry.error = "";
  if (entry.url) {
    URL.revokeObjectURL(entry.url);
    entry.url = "";
  }
  renderDocumentHistory();
  const submit = $("document-submit");
  submit.disabled = true;
  submit.dataset.busy = "true";
  showInline("document-message");
  try {
    let response;
    try {
      response = await fetch(entry.urlRequest, { credentials: "same-origin" });
    } catch {
      throw new ApiError(0);
    }
    const contentType = response.headers.get("content-type") || "";
    if (!response.ok) throw await responseError(response);
    if (!contentType.includes("wordprocessingml")) throw new ApiError(500);
    const blob = await response.blob();
    if (!documentHistory.includes(entry)) return;
    entry.url = URL.createObjectURL(blob);
    entry.filename = documentFilename(response.headers.get("content-disposition"), DOCUMENT_CONFIG[entry.type].filename);
    entry.status = "ready";
    renderDocumentHistory();
    triggerDownload(entry.url, entry.filename);
    showToast("Документ сформирован и скачан.");
  } catch (error) {
    if (!documentHistory.includes(entry)) return;
    if (error.status === 401) {
      showLogin("Сессия истекла. Войдите снова.");
      return;
    }
    entry.status = "error";
    entry.error = friendlyError(error, "documents");
    renderDocumentHistory();
    showInline("document-message", "Документ не сформирован. Подробнее см. в истории.", true);
  } finally {
    delete submit.dataset.busy;
    submit.disabled = documentHistory.some((item) => item.status === "pending");
  }
}

function submitDocument(event) {
  event.preventDefault();
  const type = new FormData($("document-form")).get("document_type") || "directions";
  if ($("document-submit").dataset.busy === "true") return;
  const urlRequest = documentRequest(type);
  if (!urlRequest) {
    showInline("document-message", "Выберите практику для формирования направлений.", true);
    return;
  }
  const entry = {
    id: ++documentSequence,
    type,
    urlRequest,
    filename: DOCUMENT_CONFIG[type].filename,
    status: "new",
    createdAt: new Intl.DateTimeFormat("ru-RU", { hour: "2-digit", minute: "2-digit" }).format(new Date()),
    url: "",
  };
  documentHistory.unshift(entry);
  generateDocument(entry);
}

function templateCard(docType) {
  return document.querySelector(`.template-card[data-template-type="${docType}"]`);
}

function renderTemplateStatuses(statuses) {
  statuses.forEach((status) => {
    const card = templateCard(status.doc_type);
    if (!card) return;
    const enabled = card.querySelector(".template-enabled");
    const reset = card.querySelector(".template-reset");
    const info = card.querySelector(".template-info");
    const statusLabel = card.querySelector(".template-status");
    enabled.disabled = !status.has_custom;
    enabled.checked = status.has_custom && status.enabled;
    reset.hidden = !status.has_custom;
    statusLabel.classList.toggle("success", status.has_custom && status.enabled);
    statusLabel.classList.toggle("neutral", !(status.has_custom && status.enabled));
    if (status.has_custom) {
      const updated = status.updated_at ? formatDate(status.updated_at.slice(0, 10)) : "";
      info.textContent = `Загружен файл: ${status.filename}${updated ? ` · ${updated}` : ""}`;
      statusLabel.textContent = status.enabled ? "Свой шаблон" : "Стандартный шаблон";
    } else {
      info.textContent = "Используется стандартный шаблон.";
      statusLabel.textContent = "Стандартный шаблон";
    }
  });
}

async function loadTemplateStatuses() {
  const statuses = await api("/documents/templates");
  renderTemplateStatuses(statuses);
}

async function downloadTemplate(docType) {
  try {
    const response = await fetch(`/documents/templates/${docType}/download`, { credentials: "same-origin" });
    if (!response.ok) throw await responseError(response);
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    triggerDownload(url, documentFilename(response.headers.get("content-disposition"), TEMPLATE_CONFIG[docType].filename));
    URL.revokeObjectURL(url);
  } catch (error) {
    showToast(friendlyError(error, "documents"), true);
  }
}

async function uploadTemplate(docType, file) {
  if (!file) return;
  if (!file.name.toLowerCase().endsWith(".docx")) {
    showInline("templates-message", "Ожидается .docx файл.", true);
    return;
  }
  const formData = new FormData();
  formData.append("file", file);
  try {
    await api(`/documents/templates/${docType}`, { method: "PUT", body: formData });
    showInline("templates-message");
    showToast(`Шаблон «${TEMPLATE_CONFIG[docType].label}» загружен и включён.`);
    await loadTemplateStatuses();
  } catch (error) {
    const text = error.detail ? `Шаблон не принят: ${error.detail}` : friendlyError(error, "general");
    showInline("templates-message", text, true);
  }
}

async function toggleTemplate(docType, enabled) {
  try {
    await api(`/documents/templates/${docType}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled }),
    });
    showToast(enabled ? "Генерация по вашему шаблону." : "Генерация по стандартному шаблону.");
    await loadTemplateStatuses();
  } catch (error) {
    showToast(friendlyError(error, "general"), true);
    await loadTemplateStatuses().catch(() => {});
  }
}

async function resetTemplate(docType) {
  if (!window.confirm(`Удалить свой шаблон «${TEMPLATE_CONFIG[docType].label}» и вернуться к стандартному?`)) return;
  try {
    await api(`/documents/templates/${docType}`, { method: "DELETE" });
    showToast("Шаблон сброшен к стандартному.");
    await loadTemplateStatuses();
  } catch (error) {
    showToast(friendlyError(error, "general"), true);
  }
}

function bindTemplateCards() {
  document.querySelectorAll(".template-card").forEach((card) => {
    const docType = card.dataset.templateType;
    card.querySelector(".template-download").addEventListener("click", () => downloadTemplate(docType));
    const fileInput = card.querySelector(".template-upload");
    fileInput.addEventListener("change", () => {
      uploadTemplate(docType, fileInput.files[0]);
      fileInput.value = "";
    });
    card.querySelector(".template-enabled").addEventListener("change", (event) => {
      toggleTemplate(docType, event.target.checked);
    });
    card.querySelector(".template-reset").addEventListener("click", () => resetTemplate(docType));
  });
}

function bindDropzone() {
  const dropzone = $("import-dropzone");
  ["dragenter", "dragover"].forEach((eventName) => {
    dropzone.addEventListener(eventName, (event) => {
      event.preventDefault();
      dropzone.classList.add("dragover");
    });
  });
  ["dragleave", "drop"].forEach((eventName) => {
    dropzone.addEventListener(eventName, (event) => {
      event.preventDefault();
      dropzone.classList.remove("dragover");
    });
  });
  dropzone.addEventListener("drop", (event) => {
    const file = event.dataTransfer.files[0];
    if (!file) return;
    const transfer = new DataTransfer();
    transfer.items.add(file);
    $("import-file").files = transfer.files;
    handleImportFile(file);
  });
}

function bindEvents() {
  window.addEventListener("hashchange", renderRoute);
  $("overview-next").addEventListener("click", (event) => {
    const button = event.currentTarget;
    const importType = button.dataset.importType;
    if (importType) {
      const currentType = document.querySelector('input[name="import-type"]:checked')?.value;
      const selector = document.querySelector(`input[name="import-type"][value="${importType}"]`);
      if (selector && currentType !== importType) {
        selector.checked = true;
        updateImportType(importType);
      }
    }
    navigate(button.dataset.routeTarget || "imports");
  });
  $("overview-retry").addEventListener("click", () => refreshData().catch(() => {}));
  $("auth-form").addEventListener("submit", submitAuth);
  $("organization-form").addEventListener("submit", submitOrganization);
  $("organization-cancel").addEventListener("click", closeOrganizationDialog);
  $("organization-dialog").addEventListener("close", restoreOrganizationDialogFocus);
  $("organization-dialog").addEventListener("cancel", (event) => {
    if (organizationCreateRequestPending) event.preventDefault();
  });
  $("organization-name").addEventListener("input", () => {
    if ($("organization-name").value.trim()) showOrganizationNameError("");
  });
  $("auth-toggle").addEventListener("click", () => {
    authMode = authMode === "login" ? "register" : "login";
    $("auth-form").reset();
    clearAuthErrors();
    showInline("auth-message");
    $("forgot-password-hint").hidden = true;
    updateAuthForm();
    $("auth-username").focus();
  });
  $("forgot-password").addEventListener("click", () => {
    $("forgot-password-hint").hidden = !$("forgot-password-hint").hidden;
  });
  $("logout-button").addEventListener("click", async () => {
    try {
      await api("/auth/logout", { method: "POST" });
    } catch {
      showToast("Сеанс завершён на этом устройстве.", false);
    } finally {
      showLogin();
    }
  });

  document.querySelectorAll('input[name="import-type"]').forEach((input) => {
    input.addEventListener("change", () => updateImportType(input.value));
  });
  $("import-file").addEventListener("change", (event) => handleImportFile(event.target.files[0]));
  $("import-file-remove").addEventListener("click", () => resetImport());
  $("import-download-report").addEventListener("click", downloadImportReport);
  $("import-add-organization").addEventListener("click", (event) => {
    openOrganizationDialog(null, event.currentTarget);
  });
  $("import-form").addEventListener("submit", submitImport);
  bindDropzone();

  $("supervisor-form").addEventListener("submit", (event) => {
    event.preventDefault();
    submitPracticeForm(event.currentTarget, "/practice/create_supervisor", "supervisor-message", "Руководитель создан.");
  });
  $("practice-form").addEventListener("submit", (event) => {
    event.preventDefault();
    submitPracticeForm(event.currentTarget, "/practice/create", "practice-message", "Практика создана.");
  });
  $("supervisor-retry").addEventListener("click", () => $("supervisor-form").requestSubmit());
  $("practice-retry").addEventListener("click", () => $("practice-form").requestSubmit());
  $("practice-tab-active").addEventListener("click", () => {
    showingArchivedPractices = false;
    renderPracticeList();
  });
  $("practice-tab-archived").addEventListener("click", () => {
    showingArchivedPractices = true;
    renderPracticeList();
  });

  $("distribution-group").addEventListener("change", () => {
    updateDistributionPracticeSelect(false);
    refreshDistributionSafely();
  });
  $("distribution-practice").addEventListener("change", refreshDistributionSafely);
  $("distribution-bulk-apply").addEventListener("click", applyBulkToAllRows);
  $("distribution-form").addEventListener("submit", submitDistribution);
  $("distribution-retry").addEventListener("click", () => {
    if ($("distribution-retry").dataset.action === "save") $("distribution-form").requestSubmit();
    else refreshDistributionSafely();
  });

  $("review-start").addEventListener("click", startReview);
  $("review-back").addEventListener("click", (event) => {
    event.preventDefault();
    setReviewStep("setup");
  });
  $("review-group").addEventListener("change", () => {
    if (!$("review-workspace").hidden) loadReviewStudents();
  });
  $("review-form").addEventListener("submit", submitReview);
  $("review-retry").addEventListener("click", loadReviewStudents);

  document.querySelectorAll('input[name="document_type"]').forEach((input) => {
    input.addEventListener("change", updateDocumentPracticeControl);
  });
  $("document-practices").addEventListener("change", handleDocumentMultiSelect);
  $("document-form").addEventListener("submit", submitDocument);

  bindTemplateCards();
}

document.addEventListener("DOMContentLoaded", () => {
  initializeChoices(Array.from(document.querySelectorAll("select")));
  initializeDatePickers();
  bindEvents();
  updateDocumentPracticeControl();
  renderDocumentHistory();
  renderRoute();
  api("/auth/me").then(showApplication).catch(() => showLogin());
});
