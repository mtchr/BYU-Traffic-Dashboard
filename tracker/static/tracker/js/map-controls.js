window.createMapControls = function ({ map, coreBounds, extendedBounds, drawnPolygons, trackingOverlay, getVehicles, refreshDashboard }) {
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

    function trackedCameraCenter() {
        const vehicle = getVehicles().find(vehicle => vehicle.vehicle_id === trackedVehicleId);
        if (vehicle?.latitude == null || vehicle.longitude == null) return null;

        const position = L.latLng(vehicle.latitude, vehicle.longitude);
        const overlay = trackingOverlay?.getBoundingClientRect();
        if (!overlay) return position;

        const viewport = map.getContainer().getBoundingClientRect();
        const centerX = viewport.left + viewport.width / 2;
        const centerY = viewport.top + viewport.height / 2;
        const markerMargin = 24;
        if (centerX < overlay.left - markerMargin || centerX > overlay.right + markerMargin
                || centerY < overlay.top - markerMargin || centerY >= overlay.bottom + markerMargin) {
            return position;
        }

        // Keep the truck visible below the tab panel on short maps.
        const markerY = Math.min(overlay.bottom + markerMargin, viewport.bottom - markerMargin);
        return map.unproject(map.project(position).subtract([0, markerY - centerY]));
    }

    function focusVehicle(vehicleId) {
        if (vehicleId === null) {
            if (cameraMode !== 'auto') resumeAutoFocus();
            return;
        }
        if (trackedVehicleId === vehicleId) return;

        cameraMode = 'vehicle';
        trackedVehicleId = vehicleId;
        requestAnimationFrame(() => {
            if (trackedVehicleId !== vehicleId) return;
            const center = trackedCameraCenter();
            if (center) map.flyTo(center, map.getZoom(), { animate: true, duration: 1 });
        });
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
            const center = trackedCameraCenter();
            if (center) {
                map.panTo(center, { animate: true, duration: 1.5 });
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
