window.createPatrolUnitsControl = function (map, trackUnit) {
    const panel = L.DomUtil.create('section', 'patrol-units');
    const heading = L.DomUtil.create('h3', 'patrol-units-heading', panel);
    heading.textContent = 'Patrol Units';
    const list = L.DomUtil.create('ul', 'patrol-units-list', panel);
    list.id = 'legend-content';
    const empty = L.DomUtil.create('li', 'patrol-units-empty', list);
    empty.textContent = 'Awaiting location data';

    const rows = new Map();
    L.DomEvent.disableClickPropagation(panel);
    L.DomEvent.disableScrollPropagation(panel);
    const control = L.control({ position: 'topleft' });
    control.onAdd = () => panel;
    control.addTo(map);

    function addRow(vehicleId) {
        const row = L.DomUtil.create('li', 'patrol-unit', list);
        const id = L.DomUtil.create('strong', 'patrol-unit-id', row);
        id.textContent = vehicleId;
        const status = L.DomUtil.create('span', 'patrol-unit-status', row);
        const time = L.DomUtil.create('span', 'patrol-unit-time', row);
        const button = L.DomUtil.create('button', 'patrol-unit-track', row);
        button.type = 'button';
        button.textContent = 'Track';
        button.setAttribute('aria-label', `Track ${vehicleId}`);
        button.addEventListener('click', () => trackUnit(vehicleId));
        const elements = { row, status, time, button };
        rows.set(vehicleId, elements);
        return elements;
    }

    return function render(units, trackedId) {
        const visible = new Set();
        empty.hidden = units.length > 0;
        for (const unit of units) {
            visible.add(unit.id);
            const { row, status, time, button } = rows.get(unit.id) || addRow(unit.id);
            row.dataset.state = unit.state;
            status.textContent = unit.label;
            status.title = unit.lot ? `${unit.label}: ${unit.lot}` : unit.label;
            time.textContent = unit.time;
            button.setAttribute('aria-pressed', String(trackedId === unit.id));
        }
        for (const [id, { row }] of rows) {
            if (!visible.has(id)) {
                row.remove();
                rows.delete(id);
            }
        }
    };
};
