window.createMapControls = function ({ map, coreBounds, extendedBounds, drawnPolygons, getVehicles, refreshDashboard }) {
    let cameraMode = 'auto';
    let currentCampusView = 'core';
    let trackedVehicleId = null;

    function resumeAutoFocus() {
        cameraMode = 'auto';
        trackedVehicleId = null;
        currentCampusView = null;
        refreshDashboard();
    }

    function useManualFocus() {
        cameraMode = 'manual';
        trackedVehicleId = null;
    }

    function trackedVehiclePosition() {
        const vehicle = getVehicles().find(vehicle => vehicle.vehicle_id === trackedVehicleId);
        return vehicle?.latitude && vehicle.longitude ? [vehicle.latitude, vehicle.longitude] : null;
    }

    function focusVehicle(vehicleId) {
        if (trackedVehicleId === vehicleId) {
            resumeAutoFocus();
            return;
        }

        cameraMode = 'vehicle';
        trackedVehicleId = vehicleId;
        const position = trackedVehiclePosition();
        if (position) {
            map.flyTo(position, map.getZoom(), { animate: true, duration: 1 });
        }
    }

    function updateCamera(needsExtendedCamera) {
        if (cameraMode === 'auto') {
            const campusView = needsExtendedCamera ? 'extended' : 'core';
            if (campusView !== currentCampusView) {
                const bounds = needsExtendedCamera ? extendedBounds : coreBounds;
                map.flyToBounds(bounds, { padding: [0, 0], animate: true, duration: 1.5 });
                currentCampusView = campusView;
            }
        } else if (cameraMode === 'vehicle' && trackedVehicleId) {
            const position = trackedVehiclePosition();
            if (position) {
                map.panTo(position, { animate: true, duration: 1.5 });
            }
        }
    }

    document.getElementById('cam-auto-btn')?.addEventListener('click', resumeAutoFocus);
    document.getElementById('cam-extended-btn')?.addEventListener('click', () => {
        useManualFocus();
        map.flyToBounds(extendedBounds, { padding: [0, 0], animate: true, duration: 1.5 });
    });
    document.getElementById('cam-zoom-in-btn')?.addEventListener('click', () => {
        if (cameraMode !== 'vehicle') useManualFocus();
        map.zoomIn();
    });
    document.getElementById('cam-zoom-out-btn')?.addEventListener('click', () => {
        if (cameraMode !== 'vehicle') useManualFocus();
        map.zoomOut();
    });

    const searchInput = document.getElementById('lot-search-input');
    const searchDropdown = document.getElementById('lot-search-dropdown');
    const searchButton = document.getElementById('lot-search-btn');

    if (searchInput && searchDropdown && searchButton) {
        function executeSearch(lotKey) {
            searchDropdown.style.display = 'none';
            const polygon = drawnPolygons[lotKey] || drawnPolygons[`Lot ${lotKey}`];

            if (polygon) {
                useManualFocus();
                map.flyToBounds(polygon.getBounds(), { padding: [40, 40], animate: true, duration: 1.5 });
                searchInput.value = '';
                searchInput.blur();
            } else {
                searchInput.style.backgroundColor = '#f8d7da';
                setTimeout(() => searchInput.style.backgroundColor = '#ffffff', 300);
            }
        }

        searchInput.addEventListener('input', () => {
            const query = searchInput.value.toLowerCase().replace(/^lot\s+/i, '').trim();
            searchDropdown.replaceChildren();
            if (!query) {
                searchDropdown.style.display = 'none';
                return;
            }

            const matches = Object.keys(drawnPolygons).filter(lotKey => {
                if (drawnPolygons[lotKey]?.isStaticIcon) return false;
                const rawName = lotKey.toLowerCase();
                const cleanName = rawName.replace(/^lot\s+/i, '').trim();
                return cleanName.includes(query) || rawName.includes(query);
            });

            for (const lotKey of matches) {
                const item = document.createElement('div');
                const displayName = lotKey.replace(/^Lot\s+/i, '').replace('_', '/');
                item.className = 'search-dropdown-item';
                item.textContent = `Lot ${displayName}`;
                item.addEventListener('click', () => executeSearch(lotKey));
                searchDropdown.appendChild(item);
            }
            searchDropdown.style.display = matches.length ? 'flex' : 'none';
        });

        searchInput.addEventListener('keypress', event => {
            if (event.key === 'Enter') {
                event.preventDefault();
                executeSearch(searchInput.value.trim());
            }
        });
        searchButton.addEventListener('click', () => executeSearch(searchInput.value.trim()));
        document.addEventListener('click', event => {
            if (!event.target.closest('.search-container')) {
                searchDropdown.style.display = 'none';
            }
        });
    }

    return {
        focusVehicle,
        updateCamera,
        get trackedVehicleId() { return trackedVehicleId; },
    };
};
