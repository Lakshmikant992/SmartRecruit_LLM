const body = document.querySelector("body"),
      modeToggle = body.querySelector(".mode-toggle"),
      sidebar = body.querySelector("nav"),
      sidebarToggle = body.querySelector(".sidebar-toggle"),
      navScrim = body.querySelector(".nav-scrim");

const csrfToken = document.querySelector('meta[name="csrf-token"]')?.content;
if (csrfToken) {
    document.querySelectorAll('form').forEach(form => {
        if (['POST', 'PUT', 'PATCH', 'DELETE'].includes((form.method || 'GET').toUpperCase()) &&
            !form.querySelector('input[name="csrf_token"]')) {
            const input = document.createElement('input');
            input.type = 'hidden';
            input.name = 'csrf_token';
            input.value = csrfToken;
            form.appendChild(input);
        }
    });

    const originalFetch = window.fetch;
    window.fetch = function(input, init = {}) {
        const method = ((init.method || 'GET')).toUpperCase();
        if (['POST', 'PUT', 'PATCH', 'DELETE'].includes(method)) {
            init.headers = new Headers(init.headers || {});
            init.headers.set('X-CSRF-Token', csrfToken);
        }
        return originalFetch(input, init);
    };
}

let getMode = localStorage.getItem("mode");
if(getMode && getMode ==="dark"){
    body.classList.toggle("dark");
}

let getStatus = localStorage.getItem("status");
if(getStatus && getStatus ==="close"){
    sidebar.classList.toggle("close");
}

modeToggle?.addEventListener("click", () =>{
    body.classList.toggle("dark");
    if(body.classList.contains("dark")){
        localStorage.setItem("mode", "dark");
    }else{
        localStorage.setItem("mode", "light");
    }
});

sidebarToggle?.addEventListener("click", () => {
    if (window.matchMedia("(max-width: 650px)").matches) {
        sidebar.classList.toggle("mobile-open");
        navScrim?.classList.toggle("visible");
        return;
    }
    sidebar.classList.toggle("close");
    if(sidebar.classList.contains("close")){
        localStorage.setItem("status", "close");
    }else{
        localStorage.setItem("status", "open");
    }
})
navScrim?.addEventListener("click", () => {
    sidebar.classList.remove("mobile-open");
    navScrim.classList.remove("visible");
});
document.querySelectorAll("nav a").forEach(link => link.addEventListener("click", () => {
    sidebar.classList.remove("mobile-open");
    navScrim?.classList.remove("visible");
}));

const currentUrl = new URL(window.location.href);
document.querySelectorAll("#primary-navigation .nav-links a").forEach(link => {
    const linkUrl = new URL(link.href, window.location.origin);
    const isCurrent = linkUrl.pathname === currentUrl.pathname &&
        linkUrl.searchParams.get("section") === currentUrl.searchParams.get("section");
    if (isCurrent) link.setAttribute("aria-current", "page");
});

const navigationSearch = document.querySelector("[data-nav-search]");
const navigationSearchStatus = document.querySelector(".navigation-search-status");
navigationSearch?.addEventListener("input", () => {
    const query = navigationSearch.value.trim().toLocaleLowerCase();
    const links = [...document.querySelectorAll("#primary-navigation .nav-links li")];
    let visibleCount = 0;
    links.forEach(item => {
        const matches = !query || item.textContent.toLocaleLowerCase().includes(query);
        item.hidden = !matches;
        if (matches) visibleCount += 1;
    });
    if (navigationSearchStatus) {
        navigationSearchStatus.textContent = query && !visibleCount
            ? "No navigation items match your search."
            : query
                ? `${visibleCount} navigation item${visibleCount === 1 ? "" : "s"} found.`
                : "";
    }
});

document.addEventListener("click", event => {
    const profileDropdown = document.querySelector(".profile-dropdown");
    if (profileDropdown && !profileDropdown.contains(event.target)) {
        profileDropdown.removeAttribute("open");
    }
});

const renderLucideIcons = () => window.lucide?.createIcons();
if (document.readyState === "complete") {
    renderLucideIcons();
} else {
    window.addEventListener("load", renderLucideIcons, {once: true});
}