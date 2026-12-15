(() => {
    const permissionMessage = 'You lack permissions to alter lots.';

    async function jsonRequest(url, options) {
        const response = await fetch(url, { credentials: 'same-origin', ...options });
        const data = await response.json().catch(() => null);
        if (!response.ok || !data) {
            const fields = Object.values(data?.fields || {}).flat().join(' ');
            const error = new Error(fields || data?.message || 'Unable to reach the layoff service.');
            error.status = response.status;
            error.code = data?.error;
            throw error;
        }
        return data;
    }

    function timeLabel(dateTime) {
        return dateTime.endsWith('T00:00:00') ? 'Midnight' : dateTime.slice(11, 16);
    }

    function scheduleLabel(record) {
        const times = `${record.starts_at.slice(11, 16)} – ${timeLabel(record.ends_at)}`;
        const state = record.state === 'active' ? 'Active' : 'Scheduled';
        return `${state} · ${record.all_day ? 'All Day · ' : ''}${times}`;
    }

    window.createLayoffController = (onActiveChange) => {
        const byId = (id) => document.getElementById(id);
        const dialog = byId('layoff-dialog');
        const api = dialog.dataset.apiUrl;
        const manage = byId('openLayoffsBtn');
        const sidebar = byId('layoff-container');
        const title = byId('layoff-title');
        const message = byId('layoff-message');
        const editor = byId('layoff-editor');
        const lotSelect = byId('layoff-lot');
        const list = byId('layoff-schedules');
        const form = byId('layoff-form');
        const allDay = byId('layoff-all-day');
        const startNow = byId('layoff-start-now');
        const untilMidnight = byId('layoff-until-midnight');
        const start = byId('layoff-start');
        const end = byId('layoff-end');

        let snapshot = null;
        let refreshRequest = null;
        let revision = 0;
        let saving = false;
        let edit = null;
        let formDay = null;
        let renderedList = '';
        let trigger = null;

        // Retire the old keys without importing any per-browser choices.
        try {
            localStorage.removeItem('savedLayoffs');
            localStorage.removeItem('hasHadLayoffs');
        } catch {
            // The shared dashboard also works when browser storage is blocked.
        }

        function setMessage(text) {
            message.textContent = text;
            message.hidden = !text;
        }

        function report(text) {
            title.textContent = 'Layoffs';
            editor.hidden = true;
            setMessage(text);
            if (!dialog.open) dialog.showModal();
        }

        function visibleRecords(data) {
            return data.layoffs.filter((record) => ['active', 'scheduled'].includes(record.state));
        }

        function renderSidebar(data) {
            const badges = visibleRecords(data).map((record) => {
                const badge = document.createElement('span');
                badge.className = 'layoff-badge';
                badge.dataset.state = record.state;
                badge.title = scheduleLabel(record);
                const lot = document.createElement('strong');
                lot.textContent = record.lot_name;
                const detail = document.createElement('span');
                const time = record.all_day ? 'All Day' : `${timeLabel(record.starts_at)} – ${timeLabel(record.ends_at)}`;
                detail.textContent = record.state === 'scheduled' ? `Scheduled · ${time}` : time;
                badge.append(lot, detail);
                return badge;
            });
            sidebar.replaceChildren(...badges);
            if (!badges.length) sidebar.textContent = 'No active or scheduled layoffs.';
        }

        function applySnapshot(data) {
            snapshot = data;
            manage.hidden = !data.can_manage_layoffs;
            renderSidebar(data);
            onActiveChange(new Set(
                visibleRecords(data).filter((record) => record.state === 'active')
                    .map((record) => record.lot_name),
            ));
            if (!dialog.open || editor.hidden) return;
            if (!data.can_manage_layoffs) {
                report(permissionMessage);
            } else if (formDay !== data.today) {
                report('The Denver business date changed. Reopen the lot to make a change.');
            } else {
                renderSchedules();
            }
        }

        function refresh() {
            if (refreshRequest) return refreshRequest;
            const requestedRevision = revision;
            const request = jsonRequest(api, { cache: 'no-store' })
                .then((data) => {
                    if (requestedRevision === revision) applySnapshot(data);
                    return data;
                })
                .catch((error) => {
                    if (requestedRevision === revision) {
                        manage.hidden = true;
                        sidebar.textContent = error.status === 401
                            ? 'Sign in again to view layoffs.' : 'Unable to refresh layoffs.';
                    }
                    throw error;
                })
                .finally(() => {
                    if (refreshRequest === request) refreshRequest = null;
                });
            refreshRequest = request;
            return request;
        }

        function updateTimeFields() {
            byId('layoff-times').hidden = allDay.checked;
            start.required = !allDay.checked && !startNow.checked;
            end.required = !allDay.checked && !untilMidnight.checked;
            start.disabled = !start.required;
            end.disabled = !end.required;
        }

        function resetForm() {
            edit = null;
            form.reset();
            byId('layoff-form-title').textContent = 'Set layoff';
            byId('layoff-save').textContent = 'Save layoff';
            byId('layoff-discard').hidden = true;
            updateTimeFields();
        }

        function beginEdit(record) {
            edit = record;
            allDay.checked = record.all_day;
            startNow.checked = record.state === 'active' || record.all_day;
            untilMidnight.checked = timeLabel(record.ends_at) === 'Midnight';
            start.value = startNow.checked ? '' : record.starts_at.slice(11, 16);
            end.value = untilMidnight.checked ? '' : record.ends_at.slice(11, 16);
            byId('layoff-form-title').textContent = 'Edit layoff';
            byId('layoff-save').textContent = 'Save changes';
            byId('layoff-discard').hidden = false;
            setMessage('');
            updateTimeFields();
            allDay.focus();
        }

        function renderSchedules() {
            const records = visibleRecords(snapshot)
                .filter((record) => String(record.lot_id) === lotSelect.value);
            const key = JSON.stringify([lotSelect.value, records, saving]);
            if (key === renderedList) return;
            renderedList = key;
            list.replaceChildren();
            for (const record of records) {
                const row = document.createElement('li');
                row.className = 'layoff-schedule';
                const description = document.createElement('span');
                description.textContent = scheduleLabel(record);
                const editButton = document.createElement('button');
                editButton.type = 'button';
                editButton.className = 'dashboard-button';
                editButton.disabled = saving;
                editButton.textContent = 'Edit';
                editButton.addEventListener('click', () => beginEdit(record));
                const cancelButton = document.createElement('button');
                cancelButton.type = 'button';
                cancelButton.className = 'dashboard-button dashboard-button--icon layoff-cancel';
                cancelButton.disabled = saving;
                cancelButton.textContent = '×';
                cancelButton.setAttribute('aria-label', 'Cancel layoff');
                cancelButton.title = 'Cancel layoff';
                cancelButton.addEventListener('click', () => {
                    if (window.confirm('Cancel this layoff?')) {
                        void write(`${record.id}/cancel/`, { version: record.version });
                    }
                });
                row.append(cancelButton, description, editButton);
                list.append(row);
            }
            form.hidden = !lotSelect.value;
        }

        async function open(lotName, source) {
            if (saving || dialog.open) return;
            trigger = source;
            try {
                const data = await refresh();
                if (dialog.open) return;
                if (!data.can_manage_layoffs) {
                    report(permissionMessage);
                    return;
                }
                const selectedLot = data.lots.find((lot) => lot.name === lotName);
                if (lotName && !selectedLot) {
                    report('This lot is unavailable for layoffs.');
                    return;
                }
                formDay = data.today;
                title.textContent = 'Manage layoffs';
                byId('layoff-date').textContent = `${formDay} · Denver time`;
                lotSelect.replaceChildren(new Option('Choose a lot', ''));
                for (const lot of data.lots) lotSelect.add(new Option(lot.name, lot.id));
                lotSelect.value = selectedLot ? String(selectedLot.id) : '';
                lotSelect.disabled = Boolean(selectedLot);
                renderedList = '';
                setMessage('');
                resetForm();
                editor.hidden = false;
                renderSchedules();
                dialog.showModal();
                if (selectedLot) allDay.focus();
                else lotSelect.focus();
            } catch (error) {
                if (!dialog.open) report(error.message);
            }
        }

        async function write(suffix, payload) {
            if (saving) return;
            saving = true;
            const lockLot = lotSelect.disabled;
            lotSelect.disabled = true;
            byId('layoff-fields').disabled = true;
            renderSchedules();
            setMessage('');
            try {
                await jsonRequest(`${api}${suffix}`, {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-CSRFToken': form.elements.csrfmiddlewaretoken.value,
                    },
                    body: JSON.stringify({ ...payload, business_date: formDay }),
                });
                resetForm();
                await refreshAfterWrite();
            } catch (error) {
                if (error.code === 'permission_denied') {
                    manage.hidden = true;
                    report(permissionMessage);
                } else if (error.status === 409) {
                    resetForm();
                    setMessage(error.message);
                    await refreshAfterWrite();
                } else {
                    setMessage(error.message);
                }
            } finally {
                saving = false;
                lotSelect.disabled = lockLot;
                byId('layoff-fields').disabled = false;
                renderSchedules();
            }
        }

        async function refreshAfterWrite() {
            revision += 1;
            refreshRequest = null;
            try {
                await refresh();
            } catch {
                setMessage('Unable to refresh layoffs. Check the latest state before making another change.');
            }
        }

        for (const checkbox of [allDay, startNow, untilMidnight]) {
            checkbox.addEventListener('change', updateTimeFields);
        }
        byId('layoff-discard').addEventListener('click', resetForm);
        byId('layoff-close').addEventListener('click', () => dialog.close());
        dialog.addEventListener('close', () => {
            if (trigger?.isConnected) trigger.focus();
            trigger = null;
        });
        manage.addEventListener('click', () => void open(null, manage));
        lotSelect.addEventListener('change', () => {
            setMessage('');
            resetForm();
            renderSchedules();
        });
        form.addEventListener('submit', (event) => {
            event.preventDefault();
            const payload = { all_day: allDay.checked };
            if (!allDay.checked) {
                payload.start = startNow.checked ? 'now' : start.value;
                payload.end = untilMidnight.checked ? 'midnight' : end.value;
            }
            if (edit) {
                void write(`${edit.id}/replace/`, { ...payload, version: edit.version });
            } else {
                void write('', { ...payload, lot_id: Number(lotSelect.value) });
            }
        });

        return { open, refresh };
    };
})();
