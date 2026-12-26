// The globe beside the sign-in form. It turns as long as the page is open, and cities connect to the server.
// It is a drawing only. No place in it comes from a real server.
(function () {
    'use strict';
    const canvas = document.querySelector('[data-door-globe]');
    if (!canvas) return;

    const TEAL = '#3FB0B3', WHITE = '#fff', GROUND = '#12191D', TEXT = '#E3EAED', LINE = '#4B5E68';
    const SIZE = 520, MIDDLE = SIZE / 2, RADIUS = 200;
    const TILT = 9;            // Degrees we look down from
    const SPEED = 8;           // Degrees in a second, so one turn takes 45 seconds
    const ONLINE = 30;         // Seconds until a city drops its connection and connects again

    // Land on a grid of dots, one row for every 4 degrees from 76 north. Natural Earth, public domain.
    const LAND = (
        '09808.05b80f4.bcac3fff.1ff923ffff.37e401bfffa.11fdc00bfffc4.007ff00fffffc0.003ff403fffffc0.003ff000fdbfff80.00' +
        '1ff80066f7ffe00.000ff800060ffff880.0003f80007d3ffff000.0000e20003ffefffe000.0000700001ffff3ffc000.0000348001ff' +
        'ef1ee0000.0000020000fffd830e0000.0000010000fffe01020000.0000007c007fff80002000.0000003f0001ff000c8000.0000003f' +
        'c0007f8000b8000.0000007fe001fc00000700.0000007ff000fc00018390.0000003fe000fc00000000.0000003fe001fc80001d00.00' +
        '00003f8003e40003f80.0000003f0003e40007fc0.0000007c000f00003fe0.000001f000380001de0.0000038000000000e0.00000600' +
        '000000000.0000080000000002.000030000000000.00004000000000.0000000000000'
    ).split('.');

    const c = canvas.getContext('2d');
    const clamp = x => Math.max(0, Math.min(1, x));
    const mix   = (a, b, p) => a + (b - a) * p;
    const part  = (t, from, length) => clamp((t - from) / length);
    const ease  = x => 1 - (1 - x) ** 3;
    const rad   = degrees => degrees * Math.PI / 180;

    // Places are points on a ball with radius 1

    const place = (latitude, longitude) => {
        const a = rad(latitude), b = rad(longitude);
        return [Math.cos(a) * Math.sin(b), Math.sin(a), Math.cos(a) * Math.cos(b)];
    };
    const dots = LAND.flatMap((row, r) => {
        const count = row.length * 4;
        return Array.from({ length: count }, (_, i) => i)
            .filter(i => parseInt(row[i >> 2], 16) >> (3 - i % 4) & 1)
            .map(i => place(76 - 4 * r, -180 + 360 * i / count));
    });
    const ring = point => Array.from({ length: 61 }, (_, i) => point(i * 6));
    const grid = [
        ...[-60, -30, 0, 30, 60].map(latitude => ring(a => place(latitude, a))),
        ...[0, 30, 60, 90, 120, 150].map(longitude => ring(a => place(a, longitude))),
    ];
    const home = place(-1.3, 36.8);
    // Name, latitude, longitude, and the side of the label. The nearest cities connect first.
    const cities = [
        ['Cairo', 30, 31.2, 'left'], ['Dubai', 25.2, 55.3, 'right'], ['Cape Town', -33.9, 18.4, 'left'],
        ['Lagos', 6.5, 3.4, 'left'], ['Mumbai', 19, 72.9, 'right'], ['London', 51.5, -.1, 'left'],
        ['Singapore', 1.4, 103.8, 'right'], ['São Paulo', -23.5, -46.6, 'left'], ['Tokyo', 35.7, 139.7, 'right'],
        ['New York', 40.7, -74, 'left'], ['Sydney', -33.9, 151.2, 'right'], ['San Francisco', 37.8, -122.4, 'left'],
    ].map(([name, latitude, longitude, side]) => {
        // The shortest way to the server, lifted from the ground in the middle
        const city = place(latitude, longitude);
        const angle = Math.acos(city.reduce((sum, v, j) => sum + v * home[j], 0));
        const arc = Array.from({ length: 49 }, (_, k) => {
            const u = k / 48, lift = 1 + Math.min(.3 * angle, .24) * Math.sin(Math.PI * u);
            return city.map((v, j) => lift * (v * Math.sin((1 - u) * angle) + home[j] * Math.sin(u * angle)) / Math.sin(angle));
        });
        return { name, city, side, arc };
    });

    function drawGlobe(t, labels) {
        // It turns fast into view, with Africa in front, and then goes on slowly the way the Earth does
        const turn = rad(32 + 100 * (1 - ease(part(t, 0, 3))) - SPEED * Math.max(0, t - 2));
        const [cos, sin, up, down] = [Math.cos(turn), Math.sin(turn), Math.cos(rad(TILT)), Math.sin(rad(TILT))];
        // Position on the canvas. The third value is above 0 on the side that faces us.
        const see = ([x, y, z]) => {
            const across = x * cos - z * sin, towards = x * sin + z * cos;
            return [MIDDLE + across * RADIUS, MIDDLE - (y * up - towards * down) * RADIUS, y * down + towards * up];
        };
        const visible = ([x, y, z]) => z > 0 || Math.hypot(x - MIDDLE, y - MIDDLE) > RADIUS;
        const follow = points => {
            c.beginPath();
            points.forEach((p, k) => {
                if (k && visible(p) && visible(points[k - 1])) { c.moveTo(points[k - 1][0], points[k - 1][1]); c.lineTo(p[0], p[1]); }
            });
            c.stroke();
        };
        const mark = (point, size, colour, name, side) => {
            const [x, y, z] = see(point);
            if (z <= 0) return;
            c.fillStyle = colour;
            c.fillRect(x - size / 2, y - size / 2, size, size);
            // Labels fade at the edge, where they would jump on and off
            const alpha = part(z, .1, .2);
            if (!labels || !alpha) return;
            const at = x + (side === 'left' ? -1 : 1) * (size / 2 + 7);
            c.globalAlpha = alpha;
            c.font = '600 14px Archivo, sans-serif';
            c.textAlign = side === 'left' ? 'right' : 'left';
            c.lineJoin = 'round';
            c.lineWidth = 4;
            c.strokeStyle = GROUND;
            c.strokeText(name, at, y + 5);
            c.fillStyle = TEXT;
            c.fillText(name, at, y + 5);
            c.globalAlpha = 1;
        };

        c.beginPath();
        c.arc(MIDDLE, MIDDLE, RADIUS, 0, 7);
        c.fillStyle = '#172328';
        c.fill();
        c.strokeStyle = '#7E949D';
        c.lineWidth = 2;
        c.stroke();
        c.strokeStyle = '#33444C';
        c.lineWidth = 1;
        grid.forEach(points => follow(points.map(see)));
        dots.forEach(dot => {
            const [x, y, z] = see(dot);
            if (z < .04) return;
            const size = 1.4 + 2.4 * z;
            c.fillStyle = z > .5 ? '#7E949D' : '#566A74';
            c.fillRect(x - size / 2, y - size / 2, size, size);
        });

        const open = cities.map((_, i) => {
            const since = t - 1.6 - i * .5;
            const second = since < 0 ? 0 : since % ONLINE;
            return { second, amount: ease(part(second, 0, .9)) * (1 - part(second, ONLINE - 1.2, .5)) };
        });
        cities.forEach(({ arc }, i) => {
            const { second, amount } = open[i];
            if (!amount) return;
            const points = arc.map(see), shown = points.filter((_, k) => k / 48 <= amount);
            c.lineCap = 'round';
            c.strokeStyle = GROUND;
            c.lineWidth = 6;
            follow(shown);
            c.strokeStyle = TEAL;
            c.lineWidth = 2.5;
            follow(shown);
            if (amount < 1) return;
            // Data goes to the server and back, again and again
            const trip = (second + i * .7) % 4.4;
            [part(trip, 0, 1.7), 1 - part(trip, 2.1, 1.7)].forEach(p => {
                if (p <= 0 || p >= 1) return;
                const k = Math.floor(p * 48), [a, b] = [points[k], points[k + 1]];
                if (!visible(a) || !visible(b)) return;
                c.fillStyle = WHITE;
                c.fillRect(mix(a[0], b[0], p * 48 - k) - 4, mix(a[1], b[1], p * 48 - k) - 4, 8, 8);
            });
        });
        cities.forEach(({ name, city, side }, i) => mark(city, 11, open[i].amount > .1 ? TEAL : LINE, name, side));
        mark(home, 20, WHITE, 'VPN server', 'right');
    }

    // Kept while the tab is open, so a wrong password or the next page does not start it again
    let elapsed = 0, before = null;
    try { elapsed = Number(sessionStorage.getItem('globe')) || 0; } catch { /* Private windows may refuse */ }
    window.addEventListener('pagehide', () => {
        try { sessionStorage.setItem('globe', elapsed); } catch { /* It starts again on the next page */ }
    });

    function draw() {
        const width = canvas.clientWidth, height = canvas.clientHeight, sharp = Math.min(devicePixelRatio || 1, 2);
        if (!width || !height) return;
        if (canvas.width !== Math.round(width * sharp) || canvas.height !== Math.round(height * sharp)) {
            canvas.width  = Math.round(width * sharp);
            canvas.height = Math.round(height * sharp);
        }
        const scale = Math.min(width, height) / SIZE;
        c.setTransform(1, 0, 0, 1, 0, 0);
        c.clearRect(0, 0, canvas.width, canvas.height);
        c.setTransform(scale * sharp, 0, 0, scale * sharp, (width - SIZE * scale) / 2 * sharp, (height - SIZE * scale) / 2 * sharp);
        // On a phone the names would be too small to read
        drawGlobe(elapsed, scale > .6);
    }

    function step(now) {
        // A tab in the background sends no frames, so a long gap does not count
        elapsed += Math.min((now - (before ?? now)) / 1000, .1);
        before = now;
        draw();
        requestAnimationFrame(step);
    }

    new ResizeObserver(draw).observe(canvas);
    if (matchMedia('(prefers-reduced-motion: reduce)').matches) {
        // For people who turned animations off on their computer: one picture with every line in place
        elapsed = 9;
        document.fonts.ready.then(draw);
    } else {
        requestAnimationFrame(step);
    }
})();
