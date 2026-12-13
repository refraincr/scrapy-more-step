(() => {
    if (location.pathname !== "/notice/search") return;

    const text = element => element?.textContent.trim().replace(/\s+/g, " ") ?? "";
    const blocked = /^(?:(?:HTTP (?:ERROR )?)?(?:403|405|412|429)(?:\b|$)|CAPTCHA\b|Access Denied\b|(?:请.{0,8})?(?:人机验证|安全验证|验证码)|(?:您的?|当前)?(?:访问过于频繁|访问频繁|访问被阻断|访问受限|拒绝访问|安全防护.{0,12}拦截))/i;

    function readRow(card) {
        const link = card.querySelector("a.content-type, a[href^='/notice/']:not([href^='/notice/search'])");
        const tags = card.querySelectorAll(".project-tag");
        const published = [...card.querySelectorAll(".desc-item")].find(item => text(item).startsWith("发布日期"));
        const date = text(published).match(/^发布日期\s*[:：]?\s*(\S+)/);
        return {
            title: text(link),
            published: date?.[1] ?? "",
            category: text(tags[1]),
            link: link?.getAttribute("href") ?? "",
        };
    }

    function readListing() {
        const heading = [...document.querySelectorAll("h1, h2")].slice(0, 4).map(text);
        const restriction = [document.title.trim(), ...heading].find(value => blocked.test(value));
        if (restriction) return {waiting: `站点提示 ${restriction}`};

        const page = Number(new URL(location.href).searchParams.get("page") ?? "1");
        const active = document.querySelector(".number.active");
        if (!Number.isSafeInteger(page) || page < 1 || (active && Number(text(active)) !== page)) {
            return {waiting: "查询页码与列表页码尚未一致"};
        }

        const cards = [...document.querySelectorAll(".project-card")];
        const count = document.body.innerText.match(/([0-9][0-9,]*)\s*个相关结果/);
        const total = count ? Number(count[1].replaceAll(",", "")) : null;
        if (!cards.length && total !== 0) return {waiting: "公告列表尚未加载"};

        const next = document.querySelector(".btn-next");
        const disabled = next?.matches(":disabled, .disabled, [aria-disabled='true']");
        const rows = cards.map(readRow);
        const descending = [...document.querySelectorAll(".active")]
            .some(item => /^(?:发布日期|发布时间)(?:倒序|从新到旧)$/.test(text(item)));
        return {page, rows, total, last: !next || !!disabled, descending};
    }

    let previous;
    let clickedPage;
    async function poll() {
        try {
            const snapshot = readListing();
            const current = JSON.stringify(snapshot);
            if (snapshot.waiting || current === previous) {
                const command = await chrome.runtime.sendMessage(snapshot).catch(() => null);
                const next = document.querySelector(".btn-next");
                if (command && snapshot.page && command.page === snapshot.page + 1 &&
                    clickedPage !== command.page && !snapshot.last && next) {
                    clickedPage = command.page;
                    next.click();
                }
            }
            previous = current;
        } finally {
            setTimeout(poll, 350);
        }
    }

    poll();
})();
