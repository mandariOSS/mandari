/**
 * Diagramme der Admin-Startseite (templates/admin/index.html): Aktivität je Monat und Vorgänge je Kommune, mit Chart.js
 * aus static/vendor/chartjs. Vorher Inline-Skript mit eingesetzten Werten (Issue #172).
 *
 * Die Werte stehen als JSON in `<script type="application/json" id="admin-diagramme">` (monate, vorgaenge, sitzungen,
 * kommunen, kommunen_vorgaenge). Der Admin lädt kein Vite-Bundle, deshalb ein schlichtes Skript ohne Module.
 */

(function () {
    'use strict';

    function daten() {
        var quelle = document.getElementById('admin-diagramme');
        if (!quelle) return null;
        try {
            return JSON.parse(quelle.textContent || '{}');
        } catch (fehler) {
            console.warn('Diagrammdaten nicht lesbar', fehler);
            return null;
        }
    }

    function zeichnen() {
        var werte = daten();
        if (!werte || typeof window.Chart !== 'function') return;
        var dunkel = document.documentElement.classList.contains('dark');
        var gitter = dunkel ? '#374151' : '#e5e7eb';
        var text = dunkel ? '#9ca3af' : '#6b7280';

        var aktivitaet = document.getElementById('activityChart');
        if (aktivitaet) {
            new window.Chart(aktivitaet, {
                type: 'bar',
                data: {
                    labels: werte.monate || [],
                    datasets: [
                        { label: 'Vorgänge', data: werte.vorgaenge || [], backgroundColor: 'rgba(99, 102, 241, 0.8)', borderRadius: 4 },
                        { label: 'Sitzungen', data: werte.sitzungen || [], backgroundColor: 'rgba(168, 85, 247, 0.8)', borderRadius: 4 },
                    ],
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    interaction: { intersect: false },
                    scales: {
                        y: { beginAtZero: true, ticks: { color: text }, grid: { color: gitter } },
                        x: { ticks: { color: text }, grid: { display: false } },
                    },
                    plugins: { legend: { labels: { color: text } } },
                },
            });
        }

        var kommunen = document.getElementById('bodyChart');
        if (kommunen) {
            new window.Chart(kommunen, {
                type: 'doughnut',
                data: {
                    labels: werte.kommunen || [],
                    datasets: [{
                        data: werte.kommunen_vorgaenge || [],
                        backgroundColor: [
                            '#6366f1', '#a855f7', '#10b981', '#f59e0b', '#ef4444',
                            '#6b7280', '#ec4899', '#22d3ee', '#84cc16', '#fb923c',
                        ],
                        borderWidth: 0,
                    }],
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    plugins: { legend: { position: 'right', labels: { color: text, boxWidth: 12, padding: 8 } } },
                },
            });
        }
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', zeichnen, { once: true });
    } else {
        zeichnen();
    }
})();
