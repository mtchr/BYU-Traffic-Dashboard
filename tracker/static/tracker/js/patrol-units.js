window.createPatrolUnitsControl = function (map, mapControls, vehicleIcons) {
    const byId = id => document.getElementById(id);
    const panel = byId('patrol-units');
    const tabs = byId('patrol-unit-tabs');
    const overviewTab = byId('patrol-units-tab');
    const overview = byId('patrol-unit-overview');
    const selection = byId('patrol-unit-selection');
    const list = byId('legend-content');
    const empty = byId('patrol-units-empty');
    const selectedLot = byId('patrol-unit-current-lot');
    const selectedTime = byId('patrol-unit-current-time');
    const activeStatus = byId('patrol-unit-active');
    const pausedStatus = byId('patrol-unit-paused');
    const detailsButton = byId('patrol-shift-details');
    const dialog = byId('patrol-shift-dialog');
    const shiftMessage = byId('patrol-shift-message');
    const shiftTotals = byId('patrol-shift-totals');
    const shiftHistory = byId('patrol-shift-history');
    const shiftVisits = byId('patrol-shift-visits');
    const entries = new Map();
    let summaries = null;
    let detailsVehicleId = null;

    L.DomEvent.disableClickPropagation(panel);
    L.DomEvent.disableScrollPropagation(panel);
    const control = L.control({ position: 'topleft' });
    control.onAdd = () => panel;
    control.addTo(map);
    panel.hidden = false;

    function formatDuration(seconds) {
        const minutes = Math.floor(seconds / 60);
        const remainder = seconds % 60;
        return `${minutes} ${minutes === 1 ? 'minute' : 'minutes'} ${remainder} ${remainder === 1 ? 'second' : 'seconds'}`;
    }

    function addVehicle(unitId) {
        const tab = L.DomUtil.create('button', 'patrol-unit-tab', tabs);
        tab.id = `patrol-unit-tab-${encodeURIComponent(unitId)}`;
        tab.type = 'button';
        tab.dataset.vehicleId = unitId;
        tab.setAttribute('role', 'tab');
        tab.setAttribute('aria-controls', selection.id);

        const iconUrl = vehicleIcons.get(unitId)?.options.iconUrl;
        if (iconUrl) {
            const frame = L.DomUtil.create('span', 'patrol-unit-icon', tab);
            const icon = L.DomUtil.create('img', '', frame);
            icon.src = iconUrl;
            icon.alt = '';
        }
        const tabLabel = L.DomUtil.create('span', '', tab);
        tabLabel.textContent = unitId;

        const row = L.DomUtil.create('li', 'patrol-unit', list);
        const name = L.DomUtil.create('strong', 'patrol-unit-id', row);
        name.textContent = unitId;
        const lot = L.DomUtil.create('span', 'patrol-unit-status', row);
        const time = L.DomUtil.create('span', 'patrol-unit-time', row);
        const entry = { tab, row, lot, time };
        entries.set(unitId, entry);
        return entry;
    }

    function renderSelection() {
        const selected = entries.get(mapControls.trackedVehicleId);
        const selectedTab = selected?.tab || overviewTab;
        for (const tab of tabs.children) {
            const active = tab === selectedTab;
            tab.setAttribute('aria-selected', String(active));
            tab.tabIndex = active ? 0 : -1;
        }
        overview.hidden = Boolean(selected);
        selection.hidden = !selected;
        if (!selected) return;

        const { id, lot, seconds, paused } = selected.unit;
        selection.setAttribute('aria-labelledby', selectedTab.id);
        selectedLot.textContent = `${id} · ${lot || 'In Transit'}`;
        selectedTime.textContent = seconds === null ? '' : formatDuration(seconds);
        activeStatus.hidden = !lot;
        pausedStatus.hidden = !paused;
    }

    function selectTab(tab) {
        mapControls.focusVehicle(tab.dataset.vehicleId ?? null);
        renderSelection();
    }

    tabs.addEventListener('click', event => {
        const tab = event.target.closest('[role="tab"]');
        if (tab) selectTab(tab);
    });

    tabs.addEventListener('keydown', event => {
        const buttons = Array.from(tabs.children);
        const current = buttons.indexOf(event.target);
        let next;
        switch (event.key) {
            case 'ArrowRight': next = (current + 1) % buttons.length; break;
            case 'ArrowLeft': next = (current + buttons.length - 1) % buttons.length; break;
            case 'Home': next = 0; break;
            case 'End': next = buttons.length - 1; break;
            default: return;
        }
        event.preventDefault();
        buttons[next].focus();
        selectTab(buttons[next]);
    });

    function renderShiftDetails() {
        const summary = summaries?.find(item => item.vehicle_id === detailsVehicleId);
        shiftMessage.hidden = Boolean(summary);
        shiftMessage.textContent = summaries ? 'No finalized visits this shift.' : 'Awaiting shift data…';
        shiftTotals.hidden = !summaries;
        byId('patrol-shift-time').textContent = formatDuration(summary?.patrol_seconds ?? 0);
        byId('patrol-shift-cleared').textContent = summary?.completed_lots ?? 0;
        byId('patrol-shift-share').textContent = `${Math.round(summary?.patrol_pct ?? 0)}%`;

        const visits = summary?.recent_visits ?? [];
        shiftHistory.hidden = visits.length === 0;
        shiftVisits.replaceChildren();
        for (const visit of visits) {
            const row = L.DomUtil.create('li', '', shiftVisits);
            const time = L.DomUtil.create('span', 'patrol-unit-time', row);
            time.textContent = formatDuration(visit.seconds);
            row.prepend(visit.lot);
        }
    }

    detailsButton.addEventListener('click', () => {
        detailsVehicleId = mapControls.trackedVehicleId;
        if (!entries.has(detailsVehicleId)) return;
        byId('patrol-shift-title').textContent = `${detailsVehicleId} · Shift details`;
        renderShiftDetails();
        dialog.showModal();
    });
    dialog.addEventListener('close', () => {
        detailsVehicleId = null;
        if (selection.hidden) overviewTab.focus();
    });

    function updateSummary(data) {
        summaries = data;
        if (dialog.open) renderShiftDetails();
    }

    function render(units) {
        const visible = new Set(units.map(unit => unit.id));
        empty.hidden = units.length > 0;
        for (const [id, { tab, row }] of entries) {
            if (!visible.has(id)) {
                if (document.activeElement === tab) overviewTab.focus();
                tab.remove();
                row.remove();
                entries.delete(id);
            }
        }

        const orderedUnits = [...units].sort((a, b) => a.id.localeCompare(b.id, 'en', { numeric: true }));
        let previousTab = overviewTab;
        let previousRow = empty;
        for (const unit of orderedUnits) {
            const entry = entries.get(unit.id) || addVehicle(unit.id);
            const { tab, row, lot, time } = entry;
            entry.unit = unit;
            if (previousTab.nextElementSibling !== tab) previousTab.after(tab);
            if (previousRow.nextElementSibling !== row) previousRow.after(row);
            previousTab = tab;
            previousRow = row;
            lot.textContent = unit.lot || 'In Transit';
            time.textContent = unit.seconds === null ? '' : formatDuration(unit.seconds);
            time.classList.toggle('patrol-unit-paused', unit.paused);
        }

        if (mapControls.trackedVehicleId !== null && !visible.has(mapControls.trackedVehicleId)) {
            mapControls.focusVehicle(null);
        }
        renderSelection();
    }

    return { render, updateSummary };
};
