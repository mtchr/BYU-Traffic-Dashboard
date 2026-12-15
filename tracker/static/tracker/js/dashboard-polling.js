window.startDashboardPolling = function ({ intervalMs, feeds, refreshLayoffs, onStatusChange }) {
    const failures = new Map();
    const pollFeeds = feeds.map(({ url, label, validate, apply }) => {
        let inFlight = false;
        let hasData = false;

        return async function poll() {
            if (inFlight) return;
            inFlight = true;
            const controller = new AbortController();
            const timeout = window.setTimeout(() => controller.abort(), 10_000);

            try {
                const response = await fetch(url, { cache: 'no-store', signal: controller.signal });
                if (!response.ok) throw new Error(`HTTP ${response.status}`);

                const data = await response.json();
                if (!validate(data)) throw new Error('Unexpected dashboard response');

                apply(data, performance.now());
                hasData = true;
                if (failures.delete(url)) onStatusChange([...failures.values()]);
            } catch (error) {
                if (!failures.has(url)) {
                    const status = hasData ? 'showing the last update.' : 'unable to load.';
                    failures.set(url, `${label}: ${status}`);
                    onStatusChange([...failures.values()]);
                    console.error(`Unable to refresh ${url}`, error);
                }
            } finally {
                window.clearTimeout(timeout);
                inFlight = false;
            }
        };
    });

    function refresh() {
        for (const poll of pollFeeds) void poll();
        void refreshLayoffs().catch(() => {
            // The layoff controller displays its own refresh errors.
        });
    }

    window.setInterval(refresh, intervalMs);
    refresh();
    return refresh;
};
