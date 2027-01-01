const state = {
  metadata: { projects: [], participants: [], outstanding: [] },
  works: [],
  payoutOperations: [],
  page: "dashboard",
  toastTimer: null,
};

const editIcon = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L8 18l-4 1 1-4Z"/></svg>';
const deleteIcon = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="m19 6-1 14H6L5 6"/><path d="M10 11v5m4-5v5"/></svg>';
const cancelIcon = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="m9 9 6 6m0-6-6 6"/></svg>';
const archiveIcon = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 4h18v5H3z"/><path d="M5 9v11h14V9"/><path d="M10 13h4"/></svg>';

const pageTitles = {
  dashboard: "Обзор",
  works: "Работы и счета",
  payouts: "Выплаты",
  team: "Команда и проекты",
};

const moneyFormatter = new Intl.NumberFormat("ru-RU", {
  style: "currency",
  currency: "RUB",
  minimumFractionDigits: 0,
  maximumFractionDigits: 2,
});

const dateFormatter = new Intl.DateTimeFormat("ru-RU", {
  day: "2-digit",
  month: "short",
  year: "numeric",
});

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (character) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  })[character]);
}

function formatMoney(cents) {
  return moneyFormatter.format((Number(cents) || 0) / 100);
}

function formatPercent(basisPoints) {
  return `${new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 }).format((Number(basisPoints) || 0) / 100)}%`;
}

function formatDate(value) {
  if (!value) return "—";
  const [year, month, day] = value.split("-").map(Number);
  return dateFormatter.format(new Date(year, month - 1, day));
}

function initials(name) {
  return String(name || "")
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0])
    .join("")
    .toLocaleUpperCase("ru-RU");
}

function participantsByLead(participants) {
  const leadId = state.metadata.participants.find(
    (participant) => participant.is_calculation_lead,
  )?.id;
  return [...participants].sort((left, right) => {
    const leadOrder = Number(right.id === leadId) - Number(left.id === leadId);
    return leadOrder || left.name.localeCompare(right.name, "ru");
  });
}

function participantAvatarClass(participantId) {
  return state.metadata.participants.some(
    (participant) =>
      participant.id === participantId && participant.is_calculation_lead,
  )
    ? "avatar avatar-lead"
    : "avatar";
}

function workCountLabel(count) {
  const mod100 = count % 100;
  const mod10 = count % 10;
  if (mod100 >= 11 && mod100 <= 14) return `${count} работ`;
  if (mod10 === 1) return `${count} работа`;
  if (mod10 >= 2 && mod10 <= 4) return `${count} работы`;
  return `${count} работ`;
}

function statusMarkup(status) {
  const labels = {
    paid: "Выплачено",
    partial: "Частично",
    unpaid: "Не закрыто",
    none: "Нет начислений",
    cancelled: "Отменён",
  };
  return `<span class="status-pill status-${escapeHtml(status)}">${labels[status] || "Не выплачено"}</span>`;
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    credentials: "same-origin",
    ...options,
    headers: {
      ...(options.body ? { "Content-Type": "application/json" } : {}),
      ...(options.headers || {}),
    },
  });
  const result = response.status === 204 ? null : await response.json().catch(() => null);
  if (response.status === 401) {
    const returnPath = `${window.location.pathname}${window.location.search}${window.location.hash}`;
    window.location.assign(`/oauth2/start?rd=${encodeURIComponent(returnPath)}`);
    throw new Error("Войдите, чтобы продолжить.");
  }
  if (!response.ok) {
    const detail = Array.isArray(result?.detail)
      ? result.detail.map((item) => item.msg).join(" ")
      : result?.detail;
    throw new Error(detail || "Не удалось выполнить действие.");
  }
  return result;
}

function queryString() {
  const params = new URLSearchParams();
  const from = document.querySelector("#filter-from").value;
  const to = document.querySelector("#filter-to").value;
  const projectId = document.querySelector("#filter-project").value;
  if (from) params.set("from_date", from);
  if (to) params.set("to_date", to);
  if (projectId) params.set("project_id", projectId);
  return params.toString();
}

function showToast(message) {
  const toast = document.querySelector("#toast");
  toast.textContent = message;
  toast.classList.add("is-visible");
  clearTimeout(state.toastTimer);
  state.toastTimer = setTimeout(() => toast.classList.remove("is-visible"), 2800);
}

function formError(form, message) {
  const error = form.querySelector("[data-form-error]");
  if (error) error.textContent = message || "";
}

function todayString() {
  const now = new Date();
  const local = new Date(now.getTime() - now.getTimezoneOffset() * 60000);
  return local.toISOString().slice(0, 10);
}

function fillSelect(select, options, placeholder, selectedValue = "") {
  select.replaceChildren();
  if (placeholder) {
    const empty = document.createElement("option");
    empty.value = "";
    empty.textContent = placeholder;
    select.append(empty);
  }
  options.forEach((option) => {
    const element = document.createElement("option");
    element.value = option.id;
    element.textContent = option.label || option.name;
    if (String(option.id) === String(selectedValue)) element.selected = true;
    select.append(element);
  });
}

function updateFilterProject() {
  const filter = document.querySelector("#filter-project");
  const selected = filter.value;
  fillSelect(filter, state.metadata.projects, "Все проекты", selected);
}

function updateWorksFilterProject() {
  const filter = document.querySelector("#works-filter-project");
  const selected = filter.value;
  fillSelect(filter, state.metadata.projects, "Все проекты", selected);
}

function renderDashboard(dashboard) {
  document.querySelector("#total-received").textContent = formatMoney(dashboard.totals.received_cents);
  document.querySelector("#total-accrued").textContent = formatMoney(dashboard.totals.accrued_cents);
  document.querySelector("#total-paid").textContent = formatMoney(dashboard.totals.paid_cents);
  document.querySelector("#total-due").textContent = payoutBalanceText(
    dashboard.totals.payout_available_cents,
  );

  const body = document.querySelector("#participant-summary");
  const empty = document.querySelector("#participant-empty");
  body.replaceChildren();
  empty.hidden = dashboard.participants.length > 0;
  participantsByLead(dashboard.participants).forEach((participant) => {
    const row = document.createElement("tr");
    row.innerHTML = `
      <td><div class="person-cell"><span class="${participantAvatarClass(participant.id)}">${escapeHtml(initials(participant.name))}</span><span>${escapeHtml(participant.name)}</span></div></td>
      <td class="money-cell">${formatMoney(participant.accrued_cents)}</td>
      <td class="money-cell">${formatMoney(participant.paid_cents)}</td>
      <td class="money-cell ${participant.payout_available_cents > 0 ? "money-positive" : participant.payout_available_cents < 0 ? "money-negative" : "money-muted"}">${payoutBalanceText(participant.payout_available_cents)}</td>
      <td>${statusMarkup(participant.status)}</td>`;
    body.append(row);
  });
  renderProjectOverview();
}

function selectedWorks() {
  const from = document.querySelector("#filter-from").value;
  const to = document.querySelector("#filter-to").value;
  const projectId = document.querySelector("#filter-project").value;
  return state.works.filter((work) => {
    if (work.voided_at) return false;
    if (from && work.date < from) return false;
    if (to && work.date > to) return false;
    if (projectId && String(work.project_id) !== projectId) return false;
    return true;
  });
}

function renderProjectOverview() {
  const container = document.querySelector("#project-overview");
  const selectedProjectId = document.querySelector("#filter-project").value;
  const fromDate = document.querySelector("#filter-from").value;
  const toDate = document.querySelector("#filter-to").value;
  const projects = new Map();
  state.metadata.projects.forEach((project) => {
    if (project.status !== "archived"
      && (!selectedProjectId || String(project.id) === selectedProjectId)) {
      projects.set(project.id, {
        name: project.name,
        amount: 0,
        received: 0,
        accrued: 0,
        paid: 0,
        due: 0,
      });
    }
  });
  state.works.filter((work) => !work.voided_at
    && (!fromDate || work.date >= fromDate)
    && (!toDate || work.date <= toDate)).forEach((work) => {
    const current = projects.get(work.project_id);
    if (!current) return;
    current.amount += work.amount_cents;
    current.received += work.received_cents;
    current.due += work.payout_available_cents;
    current.accrued += work.accrued_cents;
    current.paid += work.paid_cents;
    projects.set(work.project_id, current);
  });
  container.replaceChildren();
  if (!projects.size) {
    container.innerHTML = '<tr><td class="project-overview-empty" colspan="6">Нет проектов за выбранный период.</td></tr>';
    return;
  }
  [...projects.entries()].sort((a, b) => a[1].name.localeCompare(b[1].name, "ru")).forEach(([, project]) => {
    const row = document.createElement("tr");
    row.className = "project-summary-row";
    const fullyPaidClass =
      project.accrued > 0 && project.paid >= project.accrued
        ? "money-positive"
        : "";
    row.innerHTML = `<td><span class="project-summary-name"><i class="project-color-dot"></i>${escapeHtml(project.name)}</span></td><td class="money-cell">${formatMoney(project.amount)}</td><td class="money-cell">${formatMoney(project.received)}</td><td class="money-cell ${fullyPaidClass}">${formatMoney(project.accrued)}</td><td class="money-cell ${fullyPaidClass}">${formatMoney(project.paid)}</td><td class="money-cell ${project.due > 0 ? "money-positive" : project.due < 0 ? "money-negative" : "money-muted"}">${payoutBalanceText(project.due)}</td>`;
    container.append(row);
  });
}

function payoutBalanceText(cents) {
  return cents !== 0 ? formatMoney(cents) : "—";
}

function payoutBalanceProjects(participantId) {
  const projects = new Map();
  state.metadata.outstanding
    .filter((item) => item.participant_id === participantId)
    .forEach((item) => {
      const project = projects.get(item.project_id) || {
        id: item.project_id,
        name: item.project_name,
        amount: 0,
        items: [],
      };
      project.amount += item.payout_available_cents;
      project.items.push(item);
      projects.set(item.project_id, project);
    });
  return [...projects.values()]
    .filter((project) => project.items.some((item) => item.payout_available_cents !== 0))
    .sort((left, right) => left.name.localeCompare(right.name, "ru"));
}

function participantAccrualEntries(participantId, workId = "") {
  return state.works
    .filter((work) => !work.voided_at
      && work.received_cents > 0
      && (!workId || work.id === Number(workId)))
    .flatMap((work) => work.allocations
      .filter((allocation) => allocation.participant_id === participantId)
      .map((allocation) => ({
        id: allocation.id,
        name: `${work.project_name} · ${work.title}`,
        amount: allocation.amount_cents,
        calculatedAmount: allocation.calculated_amount_cents,
      })));
}

function renderPayoutSummary() {
  const body = document.querySelector("#payout-participant-summary");
  const empty = document.querySelector("#payout-summary-empty");
  body.replaceChildren();
  const hasPayableBalances = state.metadata.outstanding
    .some((item) => item.payout_available_cents > 0);
  document.querySelectorAll('[data-open-dialog="payout-dialog"]').forEach((button) => {
    button.disabled = !hasPayableBalances;
  });
  let hasParticipants = false;
  participantsByLead(state.metadata.participants).forEach((participant) => {
    const projects = payoutBalanceProjects(participant.id);
    if (!projects.length) return;
    hasParticipants = true;
    const total = projects.reduce((sum, project) => sum + project.amount, 0);
    const row = document.createElement("tr");
    const personCell = document.createElement("td");
    const person = document.createElement("div");
    person.className = "person-cell";
    const avatar = document.createElement("span");
    avatar.className = participantAvatarClass(participant.id);
    avatar.textContent = initials(participant.name);
    const name = document.createElement("span");
    name.textContent = participant.name;
    person.append(avatar, name);
    personCell.append(person);

    const totalCell = document.createElement("td");
    totalCell.className = "money-cell " + (
      total < 0 ? "money-negative" : total > 0 ? "money-positive" : "money-muted"
    );
    totalCell.textContent = formatMoney(total);

    const projectCell = document.createElement("td");
    const projectBreakdown = document.createElement("div");
    projectBreakdown.className = "payout-project-list";
    projects.forEach((project) => {
      const projectItem = document.createElement("span");
      projectItem.className = "payout-project-item";
      const projectName = document.createElement("span");
      projectName.textContent = project.name;
      projectItem.append(projectName);
      const amount = document.createElement("strong");
      if (project.amount < 0) amount.className = "money-negative";
      amount.textContent = formatMoney(project.amount);
      projectItem.append(amount);
      projectBreakdown.append(projectItem);
    });
    projectCell.append(projectBreakdown);

    const actionCell = document.createElement("td");
    const actions = document.createElement("div");
    actions.className = "work-row-actions";
    const addAction = (label, className, datasetName) => {
      const button = document.createElement("button");
      button.className = className;
      button.type = "button";
      button.textContent = label;
      button.dataset[datasetName] = String(participant.id);
      actions.append(button);
    };
    const editButton = document.createElement("button");
    editButton.className = "icon-action-button";
    editButton.type = "button";
    editButton.dataset.editParticipantAccrual = String(participant.id);
    editButton.setAttribute("aria-label", "Редактировать начисления");
    editButton.innerHTML = editIcon;
    actions.append(editButton);
    if (projects.some((project) => project.items
      .some((item) => item.payout_available_cents > 0))) {
      addAction("Выплатить", "button button-primary button-small", "payoutParticipant");
    }
    actionCell.append(actions);
    row.append(personCell, totalCell, projectCell, actionCell);
    body.append(row);
  });
  empty.hidden = hasParticipants;
}

function renderPayoutOperations() {
  const body = document.querySelector("#payout-operations-list");
  const empty = document.querySelector("#payout-operations-empty");
  body.replaceChildren();
  empty.hidden = state.payoutOperations.length > 0;
  state.payoutOperations.forEach((operation) => {
    const participantBreakdown = operation.participants.map((participant) =>
      `<div class="payout-history-person"><span>${escapeHtml(participant.name)}</span></div>`,
    ).join("");
    const projectBreakdown = `<div class="payout-project-list">${operation.projects.map((project) =>
      `<span class="payout-project-item">${escapeHtml(project.name)} <strong>${formatMoney(project.amount_cents)}</strong></span>`,
    ).join("")}</div>`;
    const disabled = operation.voided_at ? "disabled" : "";
    const cancelled = operation.voided_at
      ? `<small class="void-reason">Отменено: ${escapeHtml(operation.void_reason || "")}</small>`
      : "";
    const row = document.createElement("tr");
    row.innerHTML = `
      <td>${formatDate(operation.date)}${operation.reference ? `<small class="cell-note">${escapeHtml(operation.reference)}</small>` : ""}${cancelled}</td>
      <td>${participantBreakdown}</td>
      <td>${projectBreakdown}</td>
      <td class="money-cell">${formatMoney(operation.total_cents)}</td>
      <td class="payout-action-cell"><button class="payout-icon-button" type="button" data-edit-payout="${operation.id}" aria-label="Редактировать выплату" ${disabled}>${editIcon}</button></td>
      <td class="payout-action-cell"><button class="payout-icon-button payout-cancel-button" type="button" data-void-kind="payout" data-record-id="${operation.id}" aria-label="Отменить выплату" ${disabled}>${cancelIcon}</button></td>`;
    body.append(row);
  });
}

function detailLine(primary, secondary, amount, options = {}) {
  const lineClass = options.voided ? "detail-line voided-line" : "detail-line";
  const reason = options.voided && options.reason
    ? `<small class="void-reason">Причина: ${escapeHtml(options.reason)}</small>`
    : "";
  const editLabels = {
    work: "Редактировать расчёт",
    receipt: "Редактировать поступление",
    payout: "Редактировать выплату",
    accrual: "Редактировать начисления",
  };
  const edit = options.edit
    ? `<button class="icon-action-button detail-edit-icon" type="button" data-edit-${options.edit.kind}="${options.edit.id}"${options.edit.participantId ? ` data-participant-id="${options.edit.participantId}"` : ""}${options.edit.workId ? ` data-work-id="${options.edit.workId}"` : ""} aria-label="${editLabels[options.edit.kind]}">${editIcon}</button>`
    : "";
  const payout = options.payout
    ? `<button class="edit-operation-button" type="button" data-add-participant-payout="${options.payout.participantId}">Выплатить</button>`
    : "";
  const cancel = options.action
    ? `<button class="void-button" type="button" data-void-kind="${options.action.kind}" data-record-id="${options.action.id}">Отменить</button>`
    : "";
  return `<div class="${lineClass}"><span>${escapeHtml(primary)}<small>${escapeHtml(secondary)}${reason}</small></span><span class="detail-line-value">${formatMoney(amount)}<span class="detail-line-actions">${edit}${payout}${cancel}</span></span></div>`;
}

function renderWorks() {
  const body = document.querySelector("#works-list");
  const empty = document.querySelector("#works-empty");
  const filterEmpty = document.querySelector("#works-filter-empty");
  const projectId = document.querySelector("#works-filter-project").value;
  const createdFrom = document.querySelector("#works-created-from").value;
  const createdTo = document.querySelector("#works-created-to").value;
  const accrualFrom = document.querySelector("#works-accrual-from").value;
  const accrualTo = document.querySelector("#works-accrual-to").value;
  const status = document.querySelector("#works-filter-status").value;
  const works = state.works.filter((work) => {
    if (projectId && work.project_id !== Number(projectId)) return false;
    if (status && work.status !== status) return false;

    const createdDate = work.created_at?.slice(0, 10) || "";
    if (createdFrom && (!createdDate || createdDate < createdFrom)) return false;
    if (createdTo && (!createdDate || createdDate > createdTo)) return false;
    if (accrualFrom && work.date < accrualFrom) return false;
    if (accrualTo && work.date > accrualTo) return false;
    return true;
  });
  body.replaceChildren();
  empty.hidden = state.works.length > 0;
  filterEmpty.hidden = state.works.length === 0 || works.length > 0;
  works.forEach((work) => {
    const row = document.createElement("tr");
    const operationActions = `<button class="payout-icon-button work-edit-button" type="button" data-edit-work="${work.id}" aria-label="Редактировать расчёт">${editIcon}</button>${work.voided_at ? "" : `<button class="detail-action" type="button" data-add-receipt="${work.id}">Поступление</button>`}`;
    const expandButton = `<button class="work-expand" type="button" aria-label="Открыть операции и доли" aria-expanded="false" data-expand-work="${work.id}">⌄</button>`;
    row.innerHTML = `
      <td><div class="work-title-cell">${expandButton}<div class="work-title">${escapeHtml(work.title)}${work.reference ? `<small>№ ${escapeHtml(work.reference)}</small>` : ""}</div></div></td>
      <td><span class="project-label"><i class="project-color-dot"></i>${escapeHtml(work.project_name)}</span></td>
      <td>${formatDate(work.date)}</td>
      <td class="money-cell">${formatMoney(work.amount_cents)}</td>
      <td class="money-cell">${work.distribution_mode === "equal" ? formatMoney(work.deduction_cents) : "—"}</td>
      <td class="money-cell">${work.distribution_mode === "equal" ? formatPercent(work.deduction_basis_points) : "—"}</td>
      <td class="money-cell">${formatMoney(work.received_cents)}</td>
      <td class="money-cell">${formatMoney(work.accrued_cents)}</td>
      <td class="money-cell">${formatMoney(work.paid_cents)}</td>
      <td class="money-cell ${work.payout_available_cents > 0 ? "money-positive" : work.payout_available_cents < 0 ? "money-negative" : "money-muted"}">${payoutBalanceText(work.payout_available_cents)}</td>
      <td>${statusMarkup(work.status)}</td>
      <td><div class="work-row-actions">${operationActions}</div></td>`;
    body.append(row);
    const detailsRow = document.createElement("tr");
    detailsRow.className = "details-row";
    detailsRow.hidden = true;
    detailsRow.dataset.detailsFor = work.id;
    detailsRow.innerHTML = `<td colspan="12">${renderWorkDetails(work)}</td>`;
    body.append(detailsRow);
  });
}

function renderWorkDetails(work) {
  const receipts = work.receipts.map((receipt) => detailLine(
    receipt.reference || "Поступление",
    `${formatDate(receipt.date)}${receipt.voided_at ? " · отменено" : work.calculation_lead_id ? ` · ведущему закрыто поступлением ${formatMoney(receipt.lead_paid_cents)}` : " · ведущий не зафиксирован в расчёте"}`,
    receipt.amount_cents,
    receipt.voided_at
      ? { voided: true, reason: receipt.void_reason }
      : { edit: { kind: "receipt", id: receipt.id }, action: { kind: "receipt", id: receipt.id } },
  )).join("");
  const accruals = work.allocations.map((allocation) => {
    const secondary = `${formatMoney(allocation.receipt_paid_cents)} закрыто поступлением · ${formatMoney(allocation.payout_paid_cents)} выплачено вручную · ${payoutBalanceText(allocation.payout_available_cents)} остаток`;
    return detailLine(allocation.participant_name, secondary, allocation.amount_cents, {
      edit: work.voided_at || work.received_cents <= 0
        ? null
        : {
            kind: "accrual",
            id: allocation.id,
            participantId: allocation.participant_id,
            workId: work.id,
          },
      payout: allocation.payout_available_cents > 0
        ? { participantId: allocation.participant_id }
        : null,
    });
  }).join("");
  const deduction = work.distribution_mode === "equal"
    ? detailLine(
      "Удержание",
      `${formatPercent(work.deduction_basis_points)} от суммы работы`,
      work.deduction_cents,
    )
    : detailLine("Удержание", "Не задавалось", 0);
  const distributable = detailLine(
    work.distribution_mode === "equal" ? "К распределению" : "Ранее начислено",
    work.distribution_mode === "equal" ? "После удержания" : "",
    work.net_amount_cents,
  );
  const operations = work.operations.map((operation) => {
    const amount = operation.allocations.reduce((total, item) => total + item.amount_cents, 0);
    const names = operation.allocations.map((item) => item.participant_name).join(", ");
    const reallocations = operation.reallocations.reduce((total, item) => total + item.amount_cents, 0);
    return detailLine(
      operation.reference || `Операция № ${operation.id}`,
      `${formatDate(operation.date)} · ${names}${reallocations ? ` · доля ведущего уменьшена на ${formatMoney(reallocations)}` : ""}${operation.voided_at ? " · отменено" : ""}`,
      amount,
      operation.voided_at
        ? { voided: true, reason: operation.void_reason }
        : { edit: { kind: "payout", id: operation.id }, action: { kind: "payout", id: operation.id } },
    );
  }).join("");
  const workAction = work.voided_at
    ? ""
    : work.receipts.length === 0 && work.operations.length === 0
      ? `<button class="detail-action" type="button" data-delete-work="${work.id}">Удалить расчёт</button>`
      : `<button class="detail-action" type="button" data-void-work="${work.id}">Отменить расчёт</button>`;
  const activeActions = work.voided_at
    ? ""
    : `<button class="detail-action" type="button" data-add-receipt="${work.id}">＋ Поступление</button>${workAction}`;
  return `<div class="work-details">
    <div class="detail-group"><h3>Поступления</h3>${receipts || '<div class="project-empty">Поступлений пока нет.</div>'}<div class="detail-actions">${activeActions}</div></div>
    <div class="detail-group"><h3>Начисления</h3>${deduction}${distributable}${accruals || '<div class="project-empty">Начислений пока нет.</div>'}</div>
    <div class="detail-group"><h3>Операции выплат</h3>${operations || '<div class="project-empty">Выплат пока нет.</div>'}</div>
    ${work.voided_at ? `<div class="detail-group void-work-note"><h3>Расчёт отменён</h3><div class="detail-line"><span>${escapeHtml(work.void_reason)}</span><span>${formatDate(work.voided_at.slice(0, 10))}</span></div></div>` : ""}
  </div>`;
}

function renderManagement() {
  const participants = document.querySelector("#participants-list");
  const projects = document.querySelector("#projects-list");
  participants.replaceChildren();
  projects.replaceChildren();
  document.querySelector("#participants-empty").hidden = state.metadata.participants.length > 0;
  document.querySelector("#projects-empty").hidden = state.metadata.projects.length > 0;
  document.querySelector('[data-open-dialog="participant-dialog"]').disabled = state.metadata.participants.length >= 3;
  participantsByLead(state.metadata.participants).forEach((participant) => {
    const row = document.createElement("div");
    row.className = "management-row";
    const role = participant.is_calculation_lead
      ? '<span class="role-badge">Ведущий расчёта</span>'
      : `<button class="text-button role-button" type="button" data-set-calculation-lead="${participant.id}">Сделать ведущим</button>`;
    row.innerHTML = `<span class="management-name"><span class="${participantAvatarClass(participant.id)}">${escapeHtml(initials(participant.name))}</span><span>${escapeHtml(participant.name)}</span>${role}</span><span class="management-actions"><button class="icon-action-button" type="button" data-edit-participant="${participant.id}" aria-label="Редактировать участника">${editIcon}</button><button class="icon-action-button delete-icon-button" type="button" data-delete-participant="${participant.id}" aria-label="Удалить участника">${deleteIcon}</button></span>`;
    participants.append(row);
  });
  state.metadata.projects.forEach((project) => {
    const count = state.works.filter((work) => work.project_id === project.id).length;
    const archived = project.status === "archived";
    const status = archived ? "Архивный" : "Активный";
    const statusAction = archived ? "Активировать" : "В архив";
    const nextStatus = archived ? "active" : "archived";
    const row = document.createElement("div");
    row.className = "management-row";
    row.innerHTML = `<span class="management-name"><i class="project-color-dot"></i>${escapeHtml(project.name)} <span class="management-meta">${workCountLabel(count)}</span><span class="project-status-badge ${archived ? "is-archived" : ""}">${status}</span></span><span class="management-actions"><button class="icon-action-button project-status-button" type="button" data-project-status="${project.id}" data-next-status="${nextStatus}" aria-label="${statusAction}">${archiveIcon}</button><button class="icon-action-button" type="button" data-edit-project="${project.id}" aria-label="Редактировать проект">${editIcon}</button><button class="icon-action-button delete-icon-button" type="button" data-delete-project="${project.id}" aria-label="Удалить проект">${deleteIcon}</button></span>`;
    projects.append(row);
  });
}

async function refreshDashboard() {
  const query = queryString();
  const result = await api(`/api/dashboard${query ? `?${query}` : ""}`);
  renderDashboard(result);
}

async function refreshAll() {
  const [metadata, works, payoutOperations] = await Promise.all([
    api("/api/metadata"),
    api("/api/works"),
    api("/api/payout-operations"),
  ]);
  state.metadata = metadata;
  state.works = works;
  state.payoutOperations = payoutOperations;
  updateFilterProject();
  updateWorksFilterProject();
  renderWorks();
  renderManagement();
  renderPayoutSummary();
  renderPayoutOperations();
  await refreshDashboard();
}

function setPage(page) {
  state.page = page;
  document.querySelectorAll("[data-page]").forEach((section) => {
    section.classList.toggle("is-visible", section.dataset.page === page);
  });
  document.querySelectorAll("[data-page-link]").forEach((link) => {
    const active = link.dataset.pageLink === page;
    if (link.classList.contains("nav-link")) link.classList.toggle("is-active", active);
  });
  document.querySelector("#current-section").textContent = pageTitles[page];
}

function optionForWork(work) {
  return { id: work.id, label: `${work.project_name} · ${work.title}${work.reference ? ` · № ${work.reference}` : ""}` };
}

function payoutOptionsForOperation(operation, participantId = "") {
  const options = new Map(
    state.metadata.outstanding.map((item) => [item.accrual_id, item]),
  );
  operation?.allocations.forEach((allocation) => {
    const work = state.works.find((item) =>
      item.allocations.some((entry) => entry.id === allocation.accrual_id),
    );
    const current = work?.allocations.find((entry) => entry.id === allocation.accrual_id);
    options.set(allocation.accrual_id, {
      accrual_id: allocation.accrual_id,
      participant_name: allocation.participant_name,
      project_name: allocation.project_name || work?.project_name || "",
      work_title: allocation.work_title || work?.title || "",
      reference: allocation.reference || work?.reference || "",
      due_cents: (current?.due_cents || 0) + allocation.amount_cents,
      payout_available_cents: (current?.payout_available_cents || 0)
        + allocation.amount_cents,
      calculated_amount_cents: current?.calculated_amount_cents || 0,
      amount_cents: current?.amount_cents || 0,
      project_id: allocation.project_id ?? current?.project_id,
      participant_id: allocation.participant_id || current?.participant_id,
    });
  });
  return [...options.values()]
    .filter((item) => !participantId || item.participant_id === Number(participantId))
    .sort((left, right) => left.project_name.localeCompare(right.project_name, "ru")
      || left.work_title.localeCompare(right.work_title, "ru"));
}

function addPayoutAllocationRow(
  container,
  selectedId = "",
  amountValue = "",
  operation = null,
  participantId = "",
) {
  const row = document.createElement("div");
  row.className = "dynamic-row payout-allocation-row";
  const select = document.createElement("select");
  select.required = true;
  select.setAttribute("aria-label", "Начисление");
  const calculated = document.createElement("span");
  calculated.className = "payout-allocation-calculated";
  const amount = document.createElement("input");
  amount.name = "payout_amount";
  amount.required = true;
  amount.inputMode = "decimal";
  amount.placeholder = "Фактически";
  amount.value = amountValue;
  amount.setAttribute("aria-label", "Фактическая сумма выплаты");
  const remove = document.createElement("button");
  remove.type = "button";
  remove.className = "remove-row";
  remove.textContent = "×";
  remove.setAttribute("aria-label", "Убрать строку");
  remove.addEventListener("click", () => {
    row.remove();
    updatePayoutSummary();
  });
  row.append(select, calculated, amount, remove);
  container.append(row);
  const options = payoutOptionsForOperation(operation, participantId).map((item) => ({
    id: item.accrual_id,
    label: `${item.project_name} · ${item.work_title}${item.reference ? ` · № ${item.reference}` : ""}`,
  }));
  fillSelect(select, options, "Выберите начисление", selectedId);
  const updateCalculatedAmount = () => {
    const item = payoutOptionsForOperation(operation, participantId)
      .find((option) => option.accrual_id === Number(select.value));
    calculated.textContent = item ? formatMoney(item.calculated_amount_cents) : "";
    select.title = select.selectedOptions[0]?.textContent || "";
  };
  updateCalculatedAmount();
  select.addEventListener("change", () => {
    updateCalculatedAmount();
    updatePayoutSummary();
  });
  amount.addEventListener("input", updatePayoutSummary);
}

function updatePayoutSummary(preserveInput = null) {
  const form = document.querySelector("#payout-form");
  const participantId = form.elements.participant_id.value;
  const options = payoutOptionsForOperation(form._editOperation, participantId);
  const optionsById = new Map(options.map((item) => [item.accrual_id, item]));
  let total = 0;
  let calculatedTotal = 0;
  document.querySelectorAll("#payout-allocation-rows .dynamic-row").forEach((row) => {
    const accrualId = Number(row.querySelector("select").value);
    const amount = parseMoneyCents(row.querySelector("input").value);
    if (!accrualId) return;
    const item = optionsById.get(accrualId);
    if (!item) return;
    if (amount !== null) total += amount;
    calculatedTotal += item.calculated_amount_cents;
  });
  document.querySelector("#payout-calculated-total").textContent =
    `Расчётная сумма: ${formatMoney(calculatedTotal)}`;
  const totalInput = document.querySelector("#payout-total");
  const activeInput = preserveInput || document.activeElement;
  if (activeInput !== totalInput) {
    totalInput.value = total ? amountForInput(total) : "";
  }
}

function applyPayoutAggregateInput(input) {
  const target = parseSignedMoneyCents(input.value);
  if (target === null || target < 0) return;
  const container = document.querySelector("#payout-allocation-rows");
  const form = document.querySelector("#payout-form");
  const options = new Map(
    payoutOptionsForOperation(
      form._editOperation,
      form.elements.participant_id.value,
    ).map((item) => [item.accrual_id, item]),
  );
  const rows = [...container.querySelectorAll(".dynamic-row")].filter((row) => {
    const accrualId = Number(row.querySelector("select").value);
    return accrualId && options.has(accrualId);
  });
  if (!rows.length) return;
  const shares = apportionCents(target, rows, (row) => {
    const item = options.get(Number(row.querySelector("select").value));
    return item?.calculated_amount_cents || 0;
  });
  rows.forEach((row, index) => {
    row.querySelector("input").value = amountForInput(shares[index]);
  });
  updatePayoutSummary(input);
}

function setDialogDefaults() {
  document.querySelectorAll("input[type=date]").forEach((input) => {
    if (!input.value) input.value = todayString();
  });
}

function prepareWorkDialog(work = null) {
  const select = document.querySelector('#work-form [name="project_id"]');
  fillSelect(select, state.metadata.projects, "Выберите проект", work?.project_id || "");
  const rows = document.querySelector("#allocation-rows");
  rows.replaceChildren();
  participantsByLead(state.metadata.participants).slice(0, 3).forEach((participant, index) => {
    const row = document.createElement("div");
    row.className = "participant-preview-row";
    const name = document.createElement("span");
    name.className = "participant-preview-name";
    name.textContent = participant.name;
    const calculationLeadId = work?.calculation_lead_id
      || state.metadata.participants.find((item) => item.is_calculation_lead)?.id;
    if (participant.id === calculationLeadId) {
      const badge = document.createElement("span");
      badge.className = "role-badge";
      badge.textContent = "Ведущий расчёта";
      name.append(badge);
    }
    const share = document.createElement("strong");
    share.dataset.shareIndex = index;
    share.dataset.participantId = participant.id;
    share.textContent = "—";
    row.append(name, share);
    rows.append(row);
  });
  const form = document.querySelector("#work-form");
  form.querySelector(".notes-disclosure").open = false;
  form.elements.notes.value = work?.notes || "";
  delete form.dataset.editId;
  delete form.dataset.editLeadId;
  form.querySelector("h2").textContent = work ? "Редактировать расчёт" : "Расчёт по работе";
  const saveButton = form.querySelector('button[type="submit"]');
  saveButton.textContent = work ? "Сохранить изменения" : "Сохранить расчёт";
  if (work) {
    form.dataset.editId = work.id;
    form.dataset.editLeadId = work.calculation_lead_id || "";
    form.elements.title.value = work.title;
    form.elements.reference.value = work.reference || "";
    form.elements.work_date.value = work.date;
    form.elements.amount.value = amountForInput(work.amount_cents);
    form.elements.deduction_percent.value = String(work.deduction_basis_points / 100);
  }
  const teamIsReady = state.metadata.participants.length === 3
    && state.metadata.participants.filter((participant) => participant.is_calculation_lead).length === 1;
  saveButton.disabled = !teamIsReady;
  formError(
    form,
    teamIsReady ? "" : state.metadata.participants.length === 3
      ? "Назначьте ведущего расчёта в разделе «Команда и проекты»."
      : "Для расчёта добавьте ровно трёх участников в разделе «Команда и проекты».",
  );
  updateSplitPreview();
}

function prepareParticipantDialog(participant = null) {
  const form = document.querySelector("#participant-form");
  delete form.dataset.editId;
  form.querySelector("h2").textContent = participant ? "Редактировать участника" : "Новый участник";
  form.querySelector('button[type="submit"]').textContent = participant ? "Сохранить изменения" : "Добавить участника";
  if (participant) {
    form.dataset.editId = participant.id;
    form.elements.name.value = participant.name;
  }
}

function prepareProjectDialog(project = null) {
  const form = document.querySelector("#project-form");
  delete form.dataset.editId;
  form.querySelector("h2").textContent = project ? "Редактировать проект" : "Новый проект";
  form.querySelector('button[type="submit"]').textContent = project ? "Сохранить изменения" : "Добавить проект";
  if (project) {
    form.dataset.editId = project.id;
    form.elements.name.value = project.name;
  }
}

function prepareReceiptDialog(workId = "", receipt = null) {
  const select = document.querySelector('#receipt-form [name="work_id"]');
  fillSelect(select, state.works.map(optionForWork), "Выберите работу", receipt?.work_id || workId);
  const form = document.querySelector("#receipt-form");
  delete form.dataset.editId;
  form._receipt = receipt;
  form.querySelector("h2").textContent = receipt ? "Редактировать поступление" : "Записать поступление";
  form.querySelector('button[type="submit"]').textContent = receipt ? "Сохранить изменения" : "Сохранить поступление";
  if (receipt) {
    form.dataset.editId = receipt.id;
    form.elements.record_date.value = receipt.date;
    form.elements.amount.value = amountForInput(receipt.amount_cents);
    form.elements.reference.value = receipt.reference || "";
  }
  select.onchange = () => updateReceiptBalance(form);
  updateReceiptBalance(form);
}

function updateReceiptBalance(form) {
  const workId = Number(form.elements.work_id.value);
  const work = state.works.find((item) => item.id === workId);
  const balance = document.querySelector("#receipt-balance");
  if (!work) {
    balance.textContent = "";
    return;
  }
  const receipt = form._receipt;
  const alreadyReceived = Math.max(
    0,
    work.received_cents
      - (receipt?.work_id === workId ? receipt.amount_cents : 0),
  );
  balance.textContent = `По счёту ${formatMoney(work.amount_cents)} · поступило ${formatMoney(alreadyReceived)} · остаток ${formatMoney(Math.max(0, work.amount_cents - alreadyReceived))}`;
}

function preparePayoutDialog(workId = "", operation = null, participantId = "") {
  const rows = document.querySelector("#payout-allocation-rows");
  rows.replaceChildren();
  const form = document.querySelector("#payout-form");
  const participantSelect = form.elements.participant_id;
  const availableParticipantIds = new Set(
    payoutOptionsForOperation(operation)
      .filter((item) => item.payout_available_cents > 0)
      .map((item) => item.participant_id),
  );
  fillSelect(
    participantSelect,
    participantsByLead(state.metadata.participants)
      .filter((participant) => availableParticipantIds.has(participant.id)),
    "Выберите участника",
    participantId,
  );
  delete form.dataset.editId;
  form._editOperation = operation;
  form.querySelector("h2").textContent = operation ? "Редактировать выплату" : "Записать выплату";
  form.querySelector('button[type="submit"]').textContent = operation ? "Сохранить изменения" : "Сохранить выплату";
  form.dataset.currentOperationId = operation?.id || "";
  if (operation) {
    form.dataset.editId = operation.id;
    form.elements.operation_date.value = operation.date;
    form.elements.reference.value = operation.reference || "";
    participantSelect.value = operation.participant_id || "";
    participantSelect.disabled = !operation.participant_id;
    operation.allocations.forEach((allocation) => {
      addPayoutAllocationRow(
        rows,
        allocation.accrual_id,
        amountForInput(allocation.amount_cents),
        operation,
        operation.participant_id || "",
      );
    });
    if (operation.participant_id) {
      participantSelect.onchange = () => populatePayoutRows(
        rows,
        participantSelect.value,
        operation,
      );
    }
    updatePayoutSummary();
    return;
  }
  participantSelect.disabled = false;
  const selectedParticipantId = participantId || (workId
    ? state.metadata.outstanding.find((item) =>
      state.works.some((work) => work.id === Number(workId)
        && work.allocations.some((allocation) => allocation.id === item.accrual_id)))?.participant_id || ""
    : "");
  participantSelect.value = selectedParticipantId;
  if (selectedParticipantId) {
    populatePayoutRows(rows, selectedParticipantId);
  }
  participantSelect.onchange = () => {
    populatePayoutRows(rows, participantSelect.value);
  };
  updatePayoutSummary();
}

function populatePayoutRows(rows, participantId, operation = null) {
  rows.replaceChildren();
  if (!participantId) {
    updatePayoutSummary();
    return;
  }
  const savedAllocations = operation?.participant_id === Number(participantId)
    ? operation.allocations
    : null;
  if (savedAllocations) {
    savedAllocations.forEach((allocation) => {
      addPayoutAllocationRow(
        rows,
        allocation.accrual_id,
        amountForInput(allocation.amount_cents),
        operation,
        participantId,
      );
    });
  } else {
    payoutOptionsForOperation(operation, participantId).forEach((item) => {
      if (item.payout_available_cents > 0) {
        addPayoutAllocationRow(
          rows,
          item.accrual_id,
          amountForInput(item.payout_available_cents),
          operation,
          participantId,
        );
      }
    });
  }
  updatePayoutSummary();
}

function prepareParticipantAccrualDialog(participantId, workId = "") {
  const form = document.querySelector("#participant-accrual-form");
  const participant = state.metadata.participants.find(
    (item) => item.id === Number(participantId),
  );
  const entries = participantAccrualEntries(Number(participantId), workId);
  const rows = document.querySelector("#participant-accrual-projects");
  rows.replaceChildren();
  form.dataset.participantId = String(participantId);
  if (workId) form.dataset.workId = String(workId);
  else delete form.dataset.workId;
  document.querySelector("#participant-accrual-participant").textContent = participant?.name || "";
  let total = 0;
  let calculatedTotal = 0;
  entries.forEach((entry) => {
    total += entry.amount;
    calculatedTotal += entry.calculatedAmount;
    const row = document.createElement("div");
    row.className = "participant-accrual-row";
    const name = document.createElement("span");
    name.textContent = entry.name;
    const calculated = document.createElement("span");
    calculated.className = "participant-accrual-calculated";
    calculated.textContent = formatMoney(entry.calculatedAmount);
    const input = document.createElement("input");
    input.type = "text";
    input.inputMode = "decimal";
    input.autocomplete = "off";
    input.pattern = "[0-9]{1,12}([.,][0-9]{0,2})?";
    input.maxLength = 16;
    input.required = true;
    input.dataset.accrualId = String(entry.id);
    input.dataset.calculatedCents = String(entry.calculatedAmount);
    input.setAttribute("aria-label", "Начислено по работе " + entry.name);
    input.value = amountForInput(entry.amount);
    row.append(name, calculated, input);
    rows.append(row);
  });
  document.querySelector("#participant-accrual-calculated-total").textContent =
    "По расчёту: " + formatMoney(calculatedTotal);
  document.querySelector("#participant-accrual-total-input").value = amountForInput(total);
}

function openDialog(id, context = {}) {
  const dialog = document.getElementById(id);
  if (!dialog) return;
  const form = dialog.querySelector("form");
  if (form) {
    form.reset();
    formError(form, "");
  }
  setDialogDefaults();
  if (id === "work-dialog") prepareWorkDialog(context.work || null);
  if (id === "receipt-dialog") prepareReceiptDialog(context.workId || "", context.receipt || null);
  if (id === "payout-dialog") preparePayoutDialog(context.workId || "", context.operation || null, context.participantId || "");
  if (id === "participant-accrual-dialog") {
    prepareParticipantAccrualDialog(context.participantId || "", context.workId || "");
  }
  if (id === "participant-dialog") prepareParticipantDialog(context.participant || null);
  if (id === "project-dialog") prepareProjectDialog(context.project || null);
  dialog.showModal();
}

function formPayload(form) {
  return Object.fromEntries(new FormData(form).entries());
}

function moneyText(value) {
  return String(value || "").trim().replace(/\s/g, "").replace(",", ".");
}

function amountForInput(cents) {
  const value = Number(cents) || 0;
  return `${Math.floor(value / 100)}.${String(value % 100).padStart(2, "0")}`;
}

function signedAmountForInput(cents) {
  const value = Math.abs(Number(cents) || 0);
  return (Number(cents) < 0 ? "-" : "")
    + Math.floor(value / 100)
    + "."
    + String(value % 100).padStart(2, "0");
}

function parseSignedMoneyCents(value) {
  const normalized = moneyText(value);
  const match = normalized.match(/^(-?)([0-9]{1,12})(?:\.([0-9]{0,2}))?$/);
  if (!match) return null;
  const cents = Number(match[2]) * 100 + Number((match[3] || "").padEnd(2, "0"));
  return match[1] ? -cents : cents;
}

function apportionCents(delta, items, weightFor) {
  if (!items.length || !delta) return items.map(() => 0);
  const magnitude = BigInt(Math.abs(delta));
  const weights = items.map((item) => BigInt(Math.max(0, Math.abs(weightFor(item)))));
  if (weights.every((weight) => weight === 0n)) weights.fill(1n);
  const totalWeight = weights.reduce((sum, weight) => sum + weight, 0n);
  const shares = [];
  const remainders = [];
  let allocated = 0n;
  items.forEach((_, index) => {
    const numerator = magnitude * weights[index];
    const share = numerator / totalWeight;
    shares.push(share);
    remainders.push([numerator % totalWeight, index]);
    allocated += share;
  });
  const remaining = Number(magnitude - allocated);
  remainders
    .sort((left, right) => left[0] === right[0]
      ? left[1] - right[1]
      : left[0] > right[0] ? -1 : 1)
    .slice(0, remaining)
    .forEach(([, index]) => { shares[index] += 1n; });
  const sign = delta < 0 ? -1 : 1;
  return shares.map((share) => Number(share) * sign);
}

function parseMoneyCents(value) {
  const normalized = moneyText(value);
  if (!/^(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,2})?$/.test(normalized)) return null;
  const [whole, fraction = ""] = normalized.split(".");
  return Number(whole) * 100 + Number((fraction + "00").slice(0, 2));
}

function parsePercentBasisPoints(value) {
  const normalized = moneyText(value);
  if (!/^(?:0|[1-9][0-9]?|100)(?:\.[0-9]{1,2})?$/.test(normalized)) return null;
  const [whole, fraction = ""] = normalized.split(".");
  const basisPoints = Number(whole) * 100 + Number((fraction + "00").slice(0, 2));
  return basisPoints < 10000 ? basisPoints : null;
}

function updateSplitPreview() {
  const form = document.querySelector("#work-form");
  const amountInput = document.querySelector('#work-form [name="amount"]');
  const percentInput = document.querySelector('#work-form [name="deduction_percent"]');
  const grossCents = parseMoneyCents(amountInput.value);
  const basisPoints = parsePercentBasisPoints(percentInput.value);
  const deductionNode = document.querySelector("#deduction-total");
  const netNode = document.querySelector("#net-total");
  const shareNode = document.querySelector("#share-preview");
  const shares = document.querySelectorAll("#allocation-rows [data-share-index]");
  if (grossCents === null || grossCents % 100 !== 0 || basisPoints === null) {
    deductionNode.textContent = "—";
    netNode.textContent = "—";
    shareNode.textContent = "—";
    shares.forEach((share) => { share.textContent = "—"; });
    return;
  }
  const grossRubles = grossCents / 100;
  const deductionRubles = Math.floor((grossRubles * basisPoints + 5000) / 10000);
  const netRubles = grossRubles - deductionRubles;
  const commonShare = Math.floor(netRubles / 3);
  const remainder = netRubles % 3;
  const calculationLeadId = Number(form.dataset.editLeadId)
    || state.metadata.participants.find((participant) => participant.is_calculation_lead)?.id;
  const lead = state.metadata.participants.find(
    (participant) => participant.id === calculationLeadId,
  );
  deductionNode.textContent = formatMoney(deductionRubles * 100);
  netNode.textContent = formatMoney(netRubles * 100);
  shareNode.textContent = lead
    ? remainder
      ? `${formatMoney(commonShare * 100)}–${formatMoney((commonShare + remainder) * 100)}`
      : `${formatMoney(commonShare * 100)} каждому`
    : "—";
  shares.forEach((share) => {
    const participantIsLead = Number(share.dataset.participantId) === lead?.id;
    share.textContent = lead
      ? formatMoney((commonShare + (participantIsLead ? remainder : 0)) * 100)
      : "—";
  });
}

function bindForm(formId, pathBuilder, payloadBuilder, successMessage, methodBuilder = () => "POST") {
  const form = document.getElementById(formId);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    formError(form, "");
    const submitButton = form.querySelector('button[type="submit"]');
    submitButton.disabled = true;
    try {
      await api(pathBuilder(form), {
        method: methodBuilder(form),
        body: JSON.stringify(payloadBuilder(form)),
      });
      form.closest("dialog").close();
      showToast(typeof successMessage === "function" ? successMessage(form) : successMessage);
      await refreshAll();
    } catch (error) {
      formError(form, error.message);
    } finally {
      submitButton.disabled = false;
    }
  });
}

bindForm(
  "work-form",
  (form) => form.dataset.editId ? `/api/works/${Number(form.dataset.editId)}` : "/api/works",
  (form) => ({
    project_id: Number(form.elements.project_id.value),
    title: form.elements.title.value.trim(),
    reference: form.elements.reference.value.trim(),
    notes: form.elements.notes.value,
    work_date: form.elements.work_date.value,
    amount: moneyText(form.elements.amount.value),
    deduction_percent: moneyText(form.elements.deduction_percent.value),
  }),
  (form) => form.dataset.editId ? "Расчёт обновлён." : "Расчёт добавлен.",
  (form) => form.dataset.editId ? "PUT" : "POST",
);

bindForm(
  "receipt-form",
  (form) => form.dataset.editId
    ? `/api/receipts/${Number(form.dataset.editId)}`
    : `/api/works/${Number(form.elements.work_id.value)}/receipts`,
  (form) => ({
    work_id: Number(form.elements.work_id.value),
    record_date: form.elements.record_date.value,
    amount: moneyText(form.elements.amount.value),
    reference: form.elements.reference.value.trim(),
  }),
  (form) => form.dataset.editId ? "Поступление обновлено." : "Поступление записано.",
  (form) => form.dataset.editId ? "PUT" : "POST",
);

bindForm(
  "payout-form",
  (form) => form.dataset.editId
    ? `/api/payout-operations/${Number(form.dataset.editId)}`
    : "/api/payout-operations",
  (form) => ({
    participant_id: form.elements.participant_id.value
      ? Number(form.elements.participant_id.value)
      : null,
    operation_date: form.elements.operation_date.value,
    reference: form.elements.reference.value.trim(),
    allocations: [...document.querySelectorAll("#payout-allocation-rows .dynamic-row")].map((row) => ({
      accrual_id: Number(row.querySelector("select").value),
      amount: moneyText(row.querySelector("input").value),
    })),
  }),
  (form) => form.dataset.editId ? "Выплата обновлена." : "Выплата записана.",
  (form) => form.dataset.editId ? "PUT" : "POST",
);

bindForm(
  "participant-form",
  (form) => form.dataset.editId
    ? `/api/participants/${Number(form.dataset.editId)}`
    : "/api/participants",
  (form) => ({ name: form.elements.name.value.trim() }),
  (form) => form.dataset.editId ? "Участник обновлён." : "Участник добавлен.",
  (form) => form.dataset.editId ? "PUT" : "POST",
);

bindForm(
  "project-form",
  (form) => form.dataset.editId
    ? `/api/projects/${Number(form.dataset.editId)}`
    : "/api/projects",
  (form) => ({ name: form.elements.name.value.trim() }),
  (form) => form.dataset.editId ? "Проект обновлён." : "Проект добавлен.",
  (form) => form.dataset.editId ? "PUT" : "POST",
);

document.querySelectorAll("[data-open-dialog]").forEach((button) => {
  button.addEventListener("click", () => openDialog(button.dataset.openDialog));
});

document.querySelectorAll("[data-close-dialog]").forEach((button) => {
  button.addEventListener("click", () => button.closest("dialog").close());
});

document.querySelectorAll("[data-page-link]").forEach((link) => {
  link.addEventListener("click", () => setPage(link.dataset.pageLink));
});

const iconTooltip = document.createElement("div");
iconTooltip.className = "icon-tooltip";
iconTooltip.hidden = true;
iconTooltip.setAttribute("role", "tooltip");
document.body.append(iconTooltip);
let iconTooltipTarget = null;

function hideIconTooltip() {
  iconTooltip.hidden = true;
  iconTooltipTarget = null;
}

function showIconTooltip(target) {
  if (target.disabled) return;
  const label = target.dataset.tooltip || target.getAttribute("aria-label");
  if (!label) return;
  const tooltipParent = target.closest("dialog") || document.body;
  if (iconTooltip.parentElement !== tooltipParent) tooltipParent.append(iconTooltip);
  iconTooltip.textContent = label;
  iconTooltip.hidden = false;
  iconTooltipTarget = target;
  const targetRect = target.getBoundingClientRect();
  const tooltipRect = iconTooltip.getBoundingClientRect();
  const top = targetRect.top - tooltipRect.height - 7 >= 4
    ? targetRect.top - tooltipRect.height - 7
    : targetRect.bottom + 7;
  const left = Math.min(
    Math.max(8, targetRect.left + (targetRect.width - tooltipRect.width) / 2),
    window.innerWidth - tooltipRect.width - 8,
  );
  iconTooltip.style.top = `${top}px`;
  iconTooltip.style.left = `${left}px`;
}

document.addEventListener("pointerover", (event) => {
  const target = event.target.closest("button[aria-label], [data-tooltip]");
  if (target && target !== iconTooltipTarget) showIconTooltip(target);
});

document.addEventListener("pointerout", (event) => {
  if (iconTooltipTarget && !iconTooltipTarget.contains(event.relatedTarget)) {
    hideIconTooltip();
  }
});

document.addEventListener("focusin", (event) => {
  const target = event.target.closest("button[aria-label], [data-tooltip]");
  if (target) showIconTooltip(target);
});

document.addEventListener("focusout", (event) => {
  if (iconTooltipTarget && !iconTooltipTarget.contains(event.relatedTarget)) {
    hideIconTooltip();
  }
});

window.addEventListener("scroll", hideIconTooltip, true);
window.addEventListener("resize", hideIconTooltip);

function updateParticipantAccrualDialog(changedInput) {
  const totalInput = document.querySelector("#participant-accrual-total-input");
  const accrualInputs = [
    ...document.querySelectorAll("#participant-accrual-projects [data-accrual-id]"),
  ];
  if (changedInput === totalInput) {
    const target = parseMoneyCents(totalInput.value);
    const values = accrualInputs.map((input) => parseMoneyCents(input.value));
    if (target === null || values.some((value) => value === null)) return;
    const current = values.reduce((sum, value) => sum + value, 0);
    const shares = apportionCents(
      target - current,
      accrualInputs,
      (input) => Number(input.dataset.calculatedCents) || 0,
    );
    accrualInputs.forEach((input, index) => {
      input.value = amountForInput(values[index] + shares[index]);
    });
    return;
  }
  const values = accrualInputs.map((input) => parseMoneyCents(input.value));
  if (values.some((value) => value === null)) return;
  totalInput.value = amountForInput(values.reduce((sum, value) => sum + value, 0));
}

async function saveParticipantAccrualDialog(form) {
  const participantId = Number(form.dataset.participantId);
  const accrualInputs = [
    ...form.querySelectorAll("[data-accrual-id]"),
  ];
  const totalInput = form.querySelector("#participant-accrual-total-input");
  const total = parseMoneyCents(totalInput.value);
  const accrualValues = accrualInputs.map((input) => parseMoneyCents(input.value));
  if (
    total === null
    || accrualValues.some((value) => value === null || value < 1)
    || accrualValues.reduce((sum, value) => sum + value, 0) !== total
  ) {
    totalInput.focus();
    return;
  }
  const entries = new Map(
    participantAccrualEntries(participantId, form.dataset.workId || "")
      .map((entry) => [entry.id, entry]),
  );
  const adjustments = [];
  for (const input of accrualInputs) {
    const desired = parseMoneyCents(input.value);
    const entry = entries.get(Number(input.dataset.accrualId));
    if (desired === null || desired < 1 || !entry) {
      input.focus();
      return;
    }
    if (desired !== entry.amount) {
      adjustments.push({
        accrual_id: entry.id,
        amount_cents: desired,
      });
    }
  }
  if (!adjustments.length) {
    form.closest("dialog").close();
    return;
  }
  const button = form.querySelector('button[type="submit"]');
  button.disabled = true;
  formError(form, "");
  try {
    await api("/api/participants/" + participantId + "/accruals", {
      method: "PUT",
      body: JSON.stringify({ adjustments }),
    });
    form.closest("dialog").close();
    await refreshAll();
    showToast("Начисления обновлены.");
  } catch (error) {
    formError(form, error.message);
  } finally {
    button.disabled = false;
  }
}

document.querySelector("#participant-accrual-form").addEventListener("input", (event) => {
  const input = event.target.closest("#participant-accrual-total-input, [data-accrual-id]");
  if (input) updateParticipantAccrualDialog(input);
});

document.querySelector("#participant-accrual-form").addEventListener("submit", (event) => {
  event.preventDefault();
  saveParticipantAccrualDialog(event.currentTarget);
});

document.querySelector("#payout-participant-summary").addEventListener("click", async (event) => {
  const edit = event.target.closest("[data-edit-participant-accrual]");
  if (edit) {
    openDialog("participant-accrual-dialog", {
      participantId: edit.dataset.editParticipantAccrual,
    });
    return;
  }
  const payout = event.target.closest("[data-payout-participant]");
  if (payout) {
    openDialog("payout-dialog", { participantId: payout.dataset.payoutParticipant });
  }
});

document.querySelector("#payout-operations-list").addEventListener("click", async (event) => {
  const edit = event.target.closest("[data-edit-payout]");
  if (edit) {
    edit.disabled = true;
    try {
      const operation = await api(`/api/payout-operations/${edit.dataset.editPayout}`);
      openDialog("payout-dialog", { operation });
    } catch (error) {
      showToast(error.message);
    } finally {
      edit.disabled = false;
    }
    return;
  }
  const cancel = event.target.closest('[data-void-kind="payout"]');
  if (cancel) {
    confirmAction({
      title: "Отменить выплату?",
      description: "Запись останется в истории с причиной отмены и перестанет учитываться в итогах.",
      path: `/api/payout-operations/${cancel.dataset.recordId}/void`,
      success: "Выплата отменена.",
    });
  }
});

document.querySelector("#payout-total").addEventListener("input", (event) => {
  applyPayoutAggregateInput(event.currentTarget);
});

document.querySelector("#add-payout-allocation").addEventListener("click", () => {
  const form = document.querySelector("#payout-form");
  if (!form.elements.participant_id.value && !form.dataset.editId) {
    form.elements.participant_id.focus();
    return;
  }
  addPayoutAllocationRow(
    document.querySelector("#payout-allocation-rows"),
    "",
    "",
    form._editOperation,
    form.elements.participant_id.value,
  );
  updatePayoutSummary();
});
document.querySelectorAll('#work-form [name="amount"], #work-form [name="deduction_percent"]').forEach((input) => {
  input.addEventListener("input", updateSplitPreview);
});

document.querySelector("#participants-list").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-set-calculation-lead]");
  if (!button) return;
  button.disabled = true;
  try {
    await api(`/api/participants/${button.dataset.setCalculationLead}/calculation-lead`, {
      method: "POST",
    });
    await refreshAll();
  } catch (error) {
    showToast(error.message);
    button.disabled = false;
  }
});

document.querySelectorAll("#filter-from, #filter-to, #filter-project").forEach((input) => {
  input.addEventListener("change", () => {
    refreshDashboard().catch((error) => showToast(error.message));
  });
});

document.querySelectorAll("#works-filter-project, #works-created-from, #works-created-to, #works-accrual-from, #works-accrual-to, #works-filter-status").forEach((input) => {
  input.addEventListener("change", renderWorks);
});

document.querySelector("#reset-filters").addEventListener("click", () => {
  document.querySelector("#filter-from").value = "";
  document.querySelector("#filter-to").value = "";
  document.querySelector("#filter-project").value = "";
  refreshDashboard().catch((error) => showToast(error.message));
});

document.querySelector("#works-list").addEventListener("click", async (event) => {
  const expand = event.target.closest("[data-expand-work]");
  if (expand) {
    const details = document.querySelector(`[data-details-for="${expand.dataset.expandWork}"]`);
    const opening = details.hidden;
    details.hidden = !opening;
    expand.setAttribute("aria-expanded", String(opening));
    expand.setAttribute("aria-label", opening ? "Закрыть операции и доли" : "Открыть операции и доли");
    expand.textContent = opening ? "⌃" : "⌄";
    if (iconTooltipTarget === expand) showIconTooltip(expand);
    return;
  }
  const editWork = event.target.closest("[data-edit-work]");
  if (editWork) {
    const work = state.works.find((item) => item.id === Number(editWork.dataset.editWork));
    if (work) openDialog("work-dialog", { work });
    return;
  }
  const editAccrual = event.target.closest("[data-edit-accrual]");
  if (editAccrual) {
    openDialog("participant-accrual-dialog", {
      participantId: editAccrual.dataset.participantId,
      workId: editAccrual.dataset.workId,
    });
    return;
  }
  const addReceipt = event.target.closest("[data-add-receipt]");
  if (addReceipt) {
    openDialog("receipt-dialog", { workId: addReceipt.dataset.addReceipt });
    return;
  }
  const payoutParticipant = event.target.closest("[data-add-participant-payout]");
  if (payoutParticipant) {
    openDialog("payout-dialog", {
      participantId: payoutParticipant.dataset.addParticipantPayout,
    });
    return;
  }
  const addPayout = event.target.closest("[data-add-payout]");
  if (addPayout) {
    openDialog("payout-dialog", { workId: addPayout.dataset.addPayout });
    return;
  }
  const editReceipt = event.target.closest("[data-edit-receipt]");
  if (editReceipt) {
    const receiptId = Number(editReceipt.dataset.editReceipt);
    const work = state.works.find((item) => item.receipts.some((receipt) => receipt.id === receiptId));
    const receipt = work?.receipts.find((item) => item.id === receiptId);
    if (work && receipt) {
      openDialog("receipt-dialog", {
        workId: work.id,
        receipt: { ...receipt, work_id: work.id },
      });
    }
    return;
  }
  const editPayout = event.target.closest("[data-edit-payout]");
  if (editPayout) {
    editPayout.disabled = true;
    try {
      const operation = await api(`/api/payout-operations/${editPayout.dataset.editPayout}`);
      openDialog("payout-dialog", { operation });
    } catch (error) {
      showToast(error.message);
    } finally {
      editPayout.disabled = false;
    }
    return;
  }
  const voidButton = event.target.closest("[data-void-kind]");
  if (voidButton) {
    const isPayout = voidButton.dataset.voidKind === "payout";
    confirmAction({
      title: isPayout ? "Отменить выплату?" : "Отменить поступление?",
      description: "Запись останется в истории с причиной отмены и перестанет учитываться в итогах.",
      path: isPayout
        ? `/api/payout-operations/${voidButton.dataset.recordId}/void`
        : `/api/receipts/${voidButton.dataset.recordId}/void`,
      success: isPayout ? "Выплата отменена." : "Поступление отменено.",
    });
    return;
  }
  const deleteWork = event.target.closest("[data-delete-work]");
  if (deleteWork && window.confirm("Удалить расчёт без финансовых операций?")) {
    try {
      await api(`/api/works/${deleteWork.dataset.deleteWork}`, { method: "DELETE" });
      showToast("Расчёт удалён.");
      await refreshAll();
    } catch (error) {
      showToast(error.message);
    }
    return;
  }
  const voidWork = event.target.closest("[data-void-work]");
  if (voidWork) {
    confirmAction({
      title: "Отменить расчёт?",
      description: "Расчёт останется в истории, а его начисления и поступления перестанут учитываться в итогах. Сначала отмените активные поступления и выплаты.",
      path: `/api/works/${voidWork.dataset.voidWork}/void`,
      success: "Расчёт отменён.",
    });
  }
});

function confirmAction({ title, description, path, success }) {
  const dialog = document.querySelector("#confirm-dialog");
  const form = dialog.querySelector("form");
  const reason = document.querySelector("#confirm-reason");
  const submit = document.querySelector("#confirm-submit");
  document.querySelector("#confirm-title").textContent = title;
  document.querySelector("#confirm-description").textContent = description;
  reason.value = "";
  formError(form, "");
  dialog.showModal();
  form.onsubmit = async (event) => {
    event.preventDefault();
    formError(form, "");
    submit.disabled = true;
    try {
      await api(path, { method: "POST", body: JSON.stringify({ reason: reason.value.trim() }) });
      dialog.close();
      showToast(success);
      await refreshAll();
    } catch (error) {
      formError(form, error.message);
    } finally {
      submit.disabled = false;
    }
  };
}

document.querySelector("#participants-list").addEventListener("click", async (event) => {
  const edit = event.target.closest("[data-edit-participant]");
  if (edit) {
    const participant = state.metadata.participants.find(
      (item) => item.id === Number(edit.dataset.editParticipant),
    );
    if (participant) openDialog("participant-dialog", { participant });
    return;
  }
  const button = event.target.closest("[data-delete-participant]");
  if (!button || !window.confirm("Удалить участника?")) return;
  try {
    await api(`/api/participants/${button.dataset.deleteParticipant}`, { method: "DELETE" });
    showToast("Участник удалён.");
    await refreshAll();
  } catch (error) {
    showToast(error.message);
  }
});

document.querySelector("#projects-list").addEventListener("click", async (event) => {
  const statusButton = event.target.closest("[data-project-status]");
  if (statusButton) {
    statusButton.disabled = true;
    try {
      await api(`/api/projects/${statusButton.dataset.projectStatus}/status`, {
        method: "PATCH",
        body: JSON.stringify({ status: statusButton.dataset.nextStatus }),
      });
      showToast(statusButton.dataset.nextStatus === "archived"
        ? "Проект архивирован."
        : "Проект активирован.");
      await refreshAll();
    } catch (error) {
      showToast(error.message);
      statusButton.disabled = false;
    }
    return;
  }
  const edit = event.target.closest("[data-edit-project]");
  if (edit) {
    const project = state.metadata.projects.find(
      (item) => item.id === Number(edit.dataset.editProject),
    );
    if (project) openDialog("project-dialog", { project });
    return;
  }
  const button = event.target.closest("[data-delete-project]");
  if (!button || !window.confirm("Удалить проект?")) return;
  try {
    await api(`/api/projects/${button.dataset.deleteProject}`, { method: "DELETE" });
    showToast("Проект удалён.");
    await refreshAll();
  } catch (error) {
    showToast(error.message);
  }
});

document.querySelector("#logout-button").addEventListener("click", () => {
  window.location.assign("/oauth2/sign_out?rd=%2F");
});

async function initialize() {
  const session = await api("/api/session");
  if (!session.authenticated) {
    window.location.replace(`/oauth2/start?rd=${encodeURIComponent(window.location.pathname)}`);
    return;
  }
  document.querySelector("#logout-button").hidden = !session.logout_available;
  await refreshAll();
}

initialize().catch((error) => showToast(error.message));
