const API_BASE_URL = (['localhost', '127.0.0.1'].includes(window.location.hostname)) ? '' : '';

// ── State ──────────────────────────────────────────────────────────
let allAccounts = [];
let allAnalyticAccounts = [];
let allAnalyticPlans = [];
let currentBills = [];
let selectedBill = null;
let activeTab = 'pending';
let activeModalLineId = null; // Which line triggered the analytic modal

// ── Formatting ─────────────────────────────────────────────────────
const formatCurrency = (amount) =>
    new Intl.NumberFormat('es-CR', { style: 'currency', currency: 'CRC' }).format(amount);

// ── Toast System ───────────────────────────────────────────────────
function showToast(message, type = 'info') {
    const container = document.getElementById('toast-container');
    const toast = document.createElement('div');
    toast.className = `toast ${type}`;
    const icons = { success: 'check-circle', error: 'x-circle', warning: 'warning-circle', info: 'info' };
    toast.innerHTML = `<i class="ph-fill ph-${icons[type] || 'info'} text-xl"></i><span>${message}</span>`;
    container.appendChild(toast);
    setTimeout(() => { toast.classList.add('hiding'); setTimeout(() => toast.remove(), 300); }, 4000);
}

// ── Searchable Dropdown Component ──────────────────────────────────
/**
 * Creates a searchable dropdown that replaces a native <select>.
 * @param {HTMLElement} container - The parent element to render into
 * @param {Array} options - [{id, label, group?, sublabel?}]
 * @param {string} placeholder - Placeholder text
 * @param {string|number} selectedId - Currently selected option ID
 * @param {Function} onChange - Callback(selectedOption)
 * @param {Object} extra - {showCreateBtn: bool, onCreateClick: fn}
 */
function createSearchableDropdown(container, options, placeholder, selectedId, onChange, extra = {}) {
    container.innerHTML = '';
    container.classList.add('searchable-dropdown');

    // Find selected option label
    const selectedOpt = options.find(o => String(o.id) === String(selectedId));
    const displayText = selectedOpt ? selectedOpt.label : '';

    // Input
    const input = document.createElement('input');
    input.type = 'text';
    input.className = 'sd-input';
    input.placeholder = placeholder;
    input.value = displayText;
    input.setAttribute('autocomplete', 'off');

    // Hidden value
    const hiddenInput = document.createElement('input');
    hiddenInput.type = 'hidden';
    hiddenInput.className = 'sd-value';
    hiddenInput.value = selectedId || '';

    // Dropdown list
    const dropdown = document.createElement('div');
    dropdown.className = 'sd-dropdown';

    container.appendChild(input);
    container.appendChild(hiddenInput);
    container.appendChild(dropdown);

    let isOpen = false;

    function renderOptions(filter = '') {
        const term = filter.toLowerCase().trim();
        let filtered = options;
        if (term) {
            filtered = options.filter(o =>
                o.label.toLowerCase().includes(term) ||
                (o.sublabel && o.sublabel.toLowerCase().includes(term)) ||
                (o.group && o.group.toLowerCase().includes(term))
            );
        }

        // Limit rendered items for performance (show first 80)
        const limited = filtered.slice(0, 80);
        const remaining = filtered.length - limited.length;

        let html = '';

        // Group by group name if available
        const groups = {};
        limited.forEach(o => {
            const g = o.group || '';
            if (!groups[g]) groups[g] = [];
            groups[g].push(o);
        });

        for (const [groupName, items] of Object.entries(groups)) {
            if (groupName) {
                html += `<div class="sd-group-header">${groupName}</div>`;
            }
            items.forEach(o => {
                const isSelected = String(o.id) === String(hiddenInput.value);
                const sub = o.sublabel ? `<span class="sd-sublabel">${o.sublabel}</span>` : '';
                html += `<div class="sd-option ${isSelected ? 'selected' : ''}" data-id="${o.id}" data-label="${o.label.replace(/"/g, '&quot;')}">
                    <span class="sd-option-label">${o.label}</span>${sub}
                </div>`;
            });
        }

        if (remaining > 0) {
            html += `<div class="sd-more">... y ${remaining} más (sigue escribiendo para filtrar)</div>`;
        }

        if (limited.length === 0) {
            html += `<div class="sd-empty">No se encontraron resultados</div>`;
        }

        // Create button
        if (extra.showCreateBtn) {
            html += `<div class="sd-create-btn" id="sd-create-action"><i class="ph ph-plus-circle"></i> Crear nueva...</div>`;
        }

        dropdown.innerHTML = html;

        // Bind click events
        dropdown.querySelectorAll('.sd-option').forEach(el => {
            el.addEventListener('mousedown', (e) => {
                e.preventDefault();
                const id = el.dataset.id;
                const label = el.dataset.label;
                hiddenInput.value = id;
                input.value = label;
                closeDropdown();
                const opt = options.find(o => String(o.id) === String(id));
                if (onChange) onChange(opt);
            });
        });

        const createBtn = dropdown.querySelector('#sd-create-action');
        if (createBtn && extra.onCreateClick) {
            createBtn.addEventListener('mousedown', (e) => {
                e.preventDefault();
                closeDropdown();
                extra.onCreateClick();
            });
        }
    }

    function openDropdown() {
        if (isOpen) return;
        isOpen = true;
        dropdown.classList.add('open');
        renderOptions(input.value);
    }

    function closeDropdown() {
        isOpen = false;
        dropdown.classList.remove('open');
        // Restore display text if user didn't pick
        if (!hiddenInput.value && input.value) {
            input.value = '';
        } else {
            const sel = options.find(o => String(o.id) === String(hiddenInput.value));
            if (sel) input.value = sel.label;
        }
    }

    input.addEventListener('focus', () => {
        input.select();
        openDropdown();
    });

    input.addEventListener('input', () => {
        // When user types, clear the hidden value to allow fresh selection
        hiddenInput.value = '';
        renderOptions(input.value);
        if (!isOpen) openDropdown();
    });

    input.addEventListener('blur', () => {
        setTimeout(closeDropdown, 200);
    });

    // Public API
    container._getValue = () => hiddenInput.value;
    container._getSelectedOption = () => options.find(o => String(o.id) === String(hiddenInput.value));
    container._setValue = (id) => {
        hiddenInput.value = id;
        const opt = options.find(o => String(o.id) === String(id));
        input.value = opt ? opt.label : '';
    };
}

// ── Initialize ─────────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', async () => {
    // Show a loading indicator
    showToast('Cargando cuentas desde Odoo...', 'info');

    await Promise.all([
        fetchAccounts(),
        fetchAnalyticAccounts(),
        fetchAnalyticPlans()
    ]);

    const msg = `🧾 ${allAccounts.length} cuentas | 📊 ${allAnalyticAccounts.length} analíticas | 📂 ${allAnalyticPlans.length} planes`;
    if (allAccounts.length === 0 || allAnalyticAccounts.length === 0) {
        showToast(`⚠️ Carga parcial: ${msg}`, 'warning');
    } else {
        showToast(`✅ Conectado: ${msg}`, 'success');
    }
    loadDashboard();

    // Event Listeners
    document.getElementById('btn-refresh').addEventListener('click', loadDashboard);
    document.getElementById('btn-back').addEventListener('click', showDashboard);
    document.getElementById('search-input').addEventListener('input', runFilters);
    document.getElementById('priority-filter').addEventListener('change', runFilters);
    document.getElementById('sort-select').addEventListener('change', runFilters);
    document.getElementById('btn-approve-all').addEventListener('click', approveAllLines);

    // Tab Listeners
    document.getElementById('tab-pending').addEventListener('click', () => switchTab('pending'));
    document.getElementById('tab-approved').addEventListener('click', () => switchTab('approved'));

    // View Toggles
    document.getElementById('btn-view-grid').addEventListener('click', () => {
        document.getElementById('bills-grid').classList.remove('view-list');
        document.getElementById('btn-view-grid').classList.add('active');
        document.getElementById('btn-view-list').classList.remove('active');
    });
    document.getElementById('btn-view-list').addEventListener('click', () => {
        document.getElementById('bills-grid').classList.add('view-list');
        document.getElementById('btn-view-list').classList.add('active');
        document.getElementById('btn-view-grid').classList.remove('active');
    });

    // Analytic Modal
    ['btn-cancel-analytic', 'btn-close-analytic'].forEach(id => {
        document.getElementById(id).addEventListener('click', () => closeModalById('modal-analytic'));
    });
    document.getElementById('btn-save-analytic').addEventListener('click', saveNewAnalyticAccount);

    // Account Modal
    ['btn-cancel-account', 'btn-close-account'].forEach(id => {
        document.getElementById(id).addEventListener('click', () => closeModalById('modal-account'));
    });
    document.getElementById('btn-save-account').addEventListener('click', saveNewAccount);
});

// ── Tab Logic ──────────────────────────────────────────────────────
function switchTab(tab) {
    activeTab = tab;
    document.getElementById('tab-pending').classList.toggle('active', tab === 'pending');
    document.getElementById('tab-approved').classList.toggle('active', tab === 'approved');
    runFilters();
}

// ── Modal Logic ────────────────────────────────────────────────────
function openAnalyticModal(lineId) {
    activeModalLineId = lineId || null;
    const modal = document.getElementById('modal-analytic');
    modal.classList.add('active');
    document.getElementById('new-analytic-name').value = '';
    renderAnalyticPlans();
}

function closeModalById(modalId) {
    document.getElementById(modalId).classList.remove('active');
}

function openAccountModal() {
    const modal = document.getElementById('modal-account');
    modal.classList.add('active');
    document.getElementById('new-account-code').value = '';
    document.getElementById('new-account-name').value = '';
}

function renderAnalyticPlans() {
    const sel = document.getElementById('new-analytic-plan');
    sel.innerHTML = allAnalyticPlans.map(p => `<option value="${p.id}">${p.name}</option>`).join('');
}

async function saveNewAnalyticAccount() {
    const name = document.getElementById('new-analytic-name').value.trim();
    const planId = document.getElementById('new-analytic-plan').value;

    if (!name || !planId) { showToast('Nombre y Plan son requeridos', 'warning'); return; }

    const btn = document.getElementById('btn-save-analytic');
    btn.disabled = true;
    btn.innerHTML = '<i class="ph ph-spinner-gap spin"></i> Creando...';

    try {
        const res = await fetch(`${API_BASE_URL}/api/analytic-accounts`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ name, plan_id: planId })
        });
        const json = await res.json();

        if (json.status === 'success') {
            showToast(`✅ Cuenta analítica "${name}" creada exitosamente en Odoo!`, 'success');
            await fetchAnalyticAccounts();
            closeModalById('modal-analytic');
            // If we have a selected bill, re-render to update dropdowns
            if (selectedBill) {
                // Auto-select the new account on the line that triggered the modal
                renderBillDetail(json.data.id, activeModalLineId);
            }
        } else {
            showToast('Error: ' + json.message, 'error');
        }
    } catch (err) {
        showToast('Error de conexión', 'error');
    } finally {
        btn.disabled = false;
        btn.innerHTML = 'Crear en Odoo';
    }
}

async function saveNewAccount() {
    const code = document.getElementById('new-account-code').value.trim();
    const name = document.getElementById('new-account-name').value.trim();
    const accType = document.getElementById('new-account-type').value;

    if (!code || !name) { showToast('Código y Nombre son requeridos', 'warning'); return; }

    const btn = document.getElementById('btn-save-account');
    btn.disabled = true;
    btn.innerHTML = '<i class="ph ph-spinner-gap spin"></i> Creando...';

    try {
        const res = await fetch(`${API_BASE_URL}/api/accounts`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ code, name, account_type: accType })
        });
        const json = await res.json();

        if (json.status === 'success') {
            showToast(`✅ Cuenta "${code} ${name}" creada exitosamente en Odoo!`, 'success');
            await fetchAccounts();
            closeModalById('modal-account');
            if (selectedBill) renderBillDetail();
        } else {
            showToast('Error: ' + json.message, 'error');
        }
    } catch (err) {
        showToast('Error de conexión', 'error');
    } finally {
        btn.disabled = false;
        btn.innerHTML = 'Crear en Odoo';
    }
}

// ── API Calls ──────────────────────────────────────────────────────
async function fetchAccounts() {
    try {
        const res = await fetch(`${API_BASE_URL}/api/accounts`);
        const json = await res.json();
        if (json.status === 'success') {
            allAccounts = json.data;
            console.log(`📋 Loaded ${allAccounts.length} accounts`);
        } else {
            console.error('API Error Accounts:', json);
            showToast(`Error Odoo: ${json.message}`, 'error');
        }
    } catch (err) { 
        console.error('Fetch error accounts:', err);
        showToast('Error de red al cargar cuentas contables', 'error'); 
    }
}

async function fetchAnalyticAccounts() {
    try {
        const res = await fetch(`${API_BASE_URL}/api/analytic-accounts?refresh=true`);
        const json = await res.json();
        if (json.status === 'success') {
            allAnalyticAccounts = json.data;
            console.log(`📊 Loaded ${allAnalyticAccounts.length} analytic accounts`);
        } else {
            console.error('API Error Analytics:', json);
        }
    } catch (err) { 
        console.error('Error analytic accounts', err);
        showToast('Error de red al cargar cuentas analíticas', 'error');
    }
}

async function fetchAnalyticPlans() {
    try {
        const res = await fetch(`${API_BASE_URL}/api/analytic-plans`);
        const json = await res.json();
        if (json.status === 'success') allAnalyticPlans = json.data;
    } catch (err) { console.error('Error analytic plans', err); }
}

// ── Dashboard ──────────────────────────────────────────────────────
async function loadDashboard() {
    showDashboard();
    const grid = document.getElementById('bills-grid');
    const loading = document.getElementById('dashboard-loading');
    grid.classList.add('hidden');
    loading.style.display = 'flex';

    try {
        const res = await fetch(`${API_BASE_URL}/api/bills`);
        const json = await res.json();
        if (json.status === 'success') {
            currentBills = json.data;
            runFilters();
        } else { showToast('Error: ' + json.message, 'error'); }
    } catch (err) { showToast('Error de conexión', 'error'); }
    finally {
        loading.style.display = 'none';
        grid.classList.remove('hidden');
    }
}

async function loadBillDetail(billId) {
    document.getElementById('view-dashboard').classList.remove('active');
    document.getElementById('view-detail').classList.add('active');

    const lc = document.getElementById('lines-container');
    const dl = document.getElementById('detail-loading');
    lc.classList.add('hidden');
    dl.style.display = 'flex';
    document.getElementById('btn-approve-all').classList.add('hidden');

    try {
        const res = await fetch(`${API_BASE_URL}/api/bills/${billId}`);
        const json = await res.json();
        if (json.status === 'success') {
            selectedBill = json.data;
            renderBillDetail();
        } else {
            showToast('Error cargando factura: ' + json.message, 'error');
            showDashboard();
        }
    } catch (err) { showToast('Error de conexión', 'error'); showDashboard(); }
    finally {
        dl.style.display = 'none';
        lc.classList.remove('hidden');
    }
}

// ── Rendering ──────────────────────────────────────────────────────
function runFilters() {
    const term = document.getElementById('search-input').value.toLowerCase();
    const priority = document.getElementById('priority-filter').value;
    const sortMethod = document.getElementById('sort-select').value;

    let filtered = currentBills.filter(b => {
        const matchesSearch = b.partner.toLowerCase().includes(term) || b.ref.toLowerCase().includes(term);
        const matchesPriority = priority === 'Todas' || b.priority === priority;
        const matchesTab = (activeTab === 'pending' && !b.fully_classified) || (activeTab === 'approved' && b.fully_classified);
        return matchesSearch && matchesPriority && matchesTab;
    });

    document.getElementById('stat-total-bills').textContent = filtered.length;

    // Sorting
    filtered.sort((a, b) => {
        if (sortMethod === 'date-desc') return (a.date < b.date) ? 1 : -1;
        if (sortMethod === 'date-asc') return (a.date > b.date) ? 1 : -1;
        if (sortMethod === 'amount-desc') return b.total - a.total;
        if (sortMethod === 'amount-asc') return a.total - b.total;
        if (sortMethod === 'provider-asc') return a.partner.localeCompare(b.partner);
        if (sortMethod === 'priority-desc') {
            const pOrder = { "Alta": 3, "Media": 2, "Baja": 1 };
            return (pOrder[b.priority] || 0) - (pOrder[a.priority] || 0);
        }
        return 0;
    });

    renderBills(filtered);
}

function renderBills(bills) {
    const grid = document.getElementById('bills-grid');
    grid.innerHTML = '';

    if (bills.length === 0) {
        grid.innerHTML = `
            <div class="empty-state">
                <i class="ph ph-receipt"></i>
                <p>No hay facturas en esta sección.</p>
            </div>`;
        return;
    }

    bills.forEach(bill => {
        const card = document.createElement('div');
        card.className = 'bill-card';
        card.onclick = () => loadBillDetail(bill.id);

        let priorityClass = bill.priority ? bill.priority.toLowerCase() : 'baja';
        let priorityReason = bill.priority_reason ? `<div class="priority-reason">${bill.priority_reason}</div>` : '';
        let badgeHtml = `<div class="priority-badge priority-${priorityClass}">${bill.priority} ${priorityReason}</div>`;

        let daysStr = bill.days_ago > 0 ? `Hace ${bill.days_ago} días` : 'Hoy';

        card.innerHTML = `
            ${badgeHtml}
            <div class="card-header">
                <div>
                    <div class="bill-partner">🏢 ${bill.partner}</div>
                    <div class="bill-meta">
                        <span class="meta-item">📎 ${bill.ref || 'S/N'}</span>
                        <span class="meta-item">📅 ${daysStr}</span>
                    </div>
                </div>
            </div>
            <div class="bill-amount">💰 ${formatCurrency(bill.total)}</div>
            <div class="card-footer">
                <span class="line-count"><i class="ph ph-list-numbers"></i> ${bill.line_count} líneas</span>
                <i class="ph ph-arrow-right open-btn"></i>
            </div>`;
        grid.appendChild(card);
    });
}

function renderBillDetail(autoSelectAnalyticId = null, autoSelectLineId = null) {
    const b = selectedBill;
    document.getElementById('detail-partner').textContent = b.partner;
    document.getElementById('detail-ref').textContent = `Ref: ${b.ref || 'N/A'} | Fecha: ${b.date || 'Sin fecha'}`;
    document.getElementById('detail-total').textContent = formatCurrency(b.total);

    const linesBody = document.getElementById('lines-body');
    linesBody.innerHTML = '';

    // Always show "Guardar Todos"
    document.getElementById('btn-approve-all').classList.remove('hidden');

    // Prepare account options for searchable dropdown
    const accountOptions = allAccounts.map(acc => ({
        id: acc.id,
        label: `${acc.code} ${acc.name}`,
        group: acc.type_label || 'Sin Tipo',
        sublabel: acc.type_label
    }));

    // Prepare analytic options
    const analyticOptions = allAnalyticAccounts.map(ana => ({
        id: ana.id,
        label: ana.name,
        group: ana.plan_name || '',
        sublabel: ana.debit !== undefined ? `Gastos: ${formatCurrency(ana.debit)}` : ''
    }));

    b.lines.forEach(line => {
        const tr = document.createElement('tr');

        // Status badge
        let statusHtml;
        if (line.status === 'CLASSIFIED') {
            statusHtml = `<span class="status-badge status-classified"><i class="ph-fill ph-cpu"></i> IA Sugiere</span>`;
        } else if (line.status === 'ALREADY_SET') {
            statusHtml = `<span class="status-badge status-alreadyset"><i class="ph-fill ph-check-circle"></i> OK</span>`;
        } else {
            statusHtml = `<span class="status-badge status-nomatch"><i class="ph-fill ph-warning"></i> Sin Match</span>`;
        }

        // Determine which account to pre-select
        let preselectedAccountId = '';
        if (line.status === 'CLASSIFIED' && line.ai_suggestion) {
            preselectedAccountId = line.ai_suggestion.account_id;
        } else if (line.current_account_id) {
            preselectedAccountId = line.current_account_id;
        }

        // Determine pre-selected analytics from distribution
        let preselectedAnalyticId_1 = '';
        let preselectedAnalyticId_2 = '';
        if (autoSelectAnalyticId && autoSelectLineId == line.id) {
            preselectedAnalyticId_1 = autoSelectAnalyticId;
        } else if (line.analytic_distribution) {
            if (typeof line.analytic_distribution === 'object' && !Array.isArray(line.analytic_distribution)) {
                const ids = Object.keys(line.analytic_distribution);
                if (ids.length > 0) preselectedAnalyticId_1 = ids[0];
                if (ids.length > 1) preselectedAnalyticId_2 = ids[1];
            } else if (Array.isArray(line.analytic_distribution) && line.analytic_distribution.length > 0) {
                preselectedAnalyticId_1 = line.analytic_distribution[0].id || line.analytic_distribution[0];
            }
        }

        const keywordBadge = line.status === 'CLASSIFIED' && line.ai_suggestion ?
            `<div class="keyword-badge">Regla: "${line.ai_suggestion.keyword}"</div>` : '';

        tr.innerHTML = `
            <td class="col-status">${statusHtml}</td>
            <td class="col-desc">
                <div class="line-desc">${line.name || 'Sin descripción'}</div>
                <div class="line-meta">Cant: ${line.quantity} | Actual: ${line.current_account || 'N/A'}</div>
            </td>
            <td class="col-amount">${formatCurrency(line.price_subtotal)}</td>
            <td class="col-account">
                <div class="sd-container" id="sd-acc-${line.id}"></div>
                ${keywordBadge}
            </td>
            <td class="col-analytic-vin">
                <div class="analytic-input-group">
                    <div class="sd-container" id="sd-ana-vin-${line.id}"></div>
                </div>
            </td>
            <td class="col-analytic-expense">
                <div class="analytic-input-group">
                    <div class="sd-container" id="sd-ana-exp-${line.id}"></div>
                </div>
            </td>
            <td class="col-action">
                <button class="btn-save-line" onclick="updateLine(${line.id})" title="Guardar esta línea">
                    <i class="ph ph-floppy-disk"></i>
                </button>
            </td>`;
        linesBody.appendChild(tr);

        // Initialize searchable dropdowns AFTER the row is in the DOM
        const accContainer = document.getElementById(`sd-acc-${line.id}`);
        createSearchableDropdown(accContainer, accountOptions, '🔍 Buscar cuenta...', preselectedAccountId, null, {
            showCreateBtn: true,
            onCreateClick: openAccountModal
        });

        const anaVinContainer = document.getElementById(`sd-ana-vin-${line.id}`);
        createSearchableDropdown(anaVinContainer, analyticOptions, '🔍 Vehículo...', preselectedAnalyticId_1, null, {
            showCreateBtn: true,
            onCreateClick: () => openAnalyticModal(line.id)
        });

        const anaExpContainer = document.getElementById(`sd-ana-exp-${line.id}`);
        createSearchableDropdown(anaExpContainer, analyticOptions, '🔍 Gasto...', preselectedAnalyticId_2, null, {
            showCreateBtn: true,
            onCreateClick: () => openAnalyticModal(line.id)
        });
    });
}

// ── Actions ────────────────────────────────────────────────────────
function showDashboard() {
    document.getElementById('view-detail').classList.remove('active');
    document.getElementById('view-dashboard').classList.add('active');
    selectedBill = null;
}

async function updateLine(lineId) {
    const accContainer = document.getElementById(`sd-acc-${lineId}`);
    const anaVinContainer = document.getElementById(`sd-ana-vin-${lineId}`);
    const anaExpContainer = document.getElementById(`sd-ana-exp-${lineId}`);
    
    const accountId = accContainer._getValue();
    const analyticId_1 = anaVinContainer._getValue();
    const analyticId_2 = anaExpContainer._getValue();

    if (!accountId) { showToast('Debes seleccionar una cuenta contable', 'warning'); return; }

    // Get account info for learning
    const selectedAcc = accContainer._getSelectedOption();
    const accountCode = selectedAcc ? selectedAcc.label.split(' ')[0] : '';
    const accountName = selectedAcc ? selectedAcc.label.substring(accountCode.length + 1) : '';

    const btn = accContainer.closest('tr').querySelector('.btn-save-line');
    btn.innerHTML = '<i class="ph ph-spinner-gap spin"></i>';
    btn.disabled = true;

    try {
        const res = await fetch(`${API_BASE_URL}/api/lines/${lineId}`, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ 
                account_id: accountId, 
                analytic_id_1: analyticId_1,
                analytic_id_2: analyticId_2,
                account_code: accountCode, 
                account_name: accountName 
            })
        });

        const json = await res.json();
        if (json.status === 'success') {
            showToast('✅ Línea actualizada con éxito', 'success');
            const badge = accContainer.closest('tr').querySelector('.status-badge');
            badge.className = 'status-badge status-alreadyset';
            badge.innerHTML = '<i class="ph-fill ph-check-circle"></i> Guardado';
        } else {
            showToast('Error: ' + json.message, 'error');
        }
    } catch (err) { showToast('Error de conexión', 'error'); }
    finally {
        btn.innerHTML = '<i class="ph ph-floppy-disk"></i>';
        btn.disabled = false;
    }
}

async function approveAllLines() {
    if (!selectedBill) return;

    // Collect ALL lines that have an account selected
    const linesToUpdate = [];
    selectedBill.lines.forEach(l => {
        const accContainer = document.getElementById(`sd-acc-${l.id}`);
        const anaVinContainer = document.getElementById(`sd-ana-vin-${l.id}`);
        const anaExpContainer = document.getElementById(`sd-ana-exp-${l.id}`);
        if (!accContainer || !anaVinContainer || !anaExpContainer) return;

        const accountId = accContainer._getValue();
        const analyticId_1 = anaVinContainer._getValue();
        const analyticId_2 = anaExpContainer._getValue();
        if (!accountId) return;

        const selectedAcc = accContainer._getSelectedOption();
        const accountCode = selectedAcc ? selectedAcc.label.split(' ')[0] : '';
        const accountName = selectedAcc ? selectedAcc.label.substring(accountCode.length + 1) : '';

        linesToUpdate.push({
            id: l.id,
            account_id: accountId,
            analytic_id_1: analyticId_1 || null,
            analytic_id_2: analyticId_2 || null,
            account_code: accountCode,
            account_name: accountName
        });
    });

    if (linesToUpdate.length === 0) {
        showToast('No hay líneas con cuenta seleccionada para guardar', 'info');
        return;
    }

    const btn = document.getElementById('btn-approve-all');
    const btnOrigHtml = btn.innerHTML;
    btn.innerHTML = '<i class="ph ph-spinner-gap spin"></i> Guardando todas...';
    btn.disabled = true;

    try {
        const res = await fetch(`${API_BASE_URL}/api/bills/${selectedBill.id}/approve-all`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ lines: linesToUpdate })
        });

        const json = await res.json();
        if (json.status === 'success') {
            showToast(`🎉 ${json.data.updated_count} líneas guardadas exitosamente`, 'success');
            if (json.data.errors && json.data.errors.length > 0) {
                showToast(`⚠️ ${json.data.errors.length} errores`, 'warning');
            }
            loadBillDetail(selectedBill.id);
        } else { showToast('Error: ' + json.message, 'error'); }
    } catch (err) { showToast('Error de conexión', 'error'); }
    finally {
        btn.innerHTML = btnOrigHtml;
        btn.disabled = false;
    }
}
