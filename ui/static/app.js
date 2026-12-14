/* Progressive enhancement for live filtering, evidence drawer, and review actions */
(function () {
  "use strict";

  const drawer = document.getElementById("evidence-drawer");
  const drawerBody = document.getElementById("evidence-drawer-body");

  // Open Evidence Drawer via fetch
  document.addEventListener("click", async (event) => {
    const trigger = event.target.closest("[data-evidence-url]");
    if (!trigger || !drawer || !drawerBody) return;

    event.preventDefault();
    const url = trigger.getAttribute("data-evidence-url");
    drawerBody.innerHTML = "<div class='empty-state'><p>Loading evidence…</p></div>";
    if (typeof drawer.showModal === "function") {
      drawer.showModal();
    } else {
      drawer.setAttribute("open", "");
    }

    try {
      const resp = await fetch(url, {
        headers: { "X-Requested-With": "fetch" },
      });
      drawerBody.innerHTML = await resp.text();
    } catch (err) {
      drawerBody.innerHTML = "<div class='empty-state'><p>Failed to load evidence.</p></div>";
    }
  });

  // Light-dismiss drawer on backdrop click
  if (drawer) {
    drawer.addEventListener("click", (event) => {
      if (event.target === drawer) {
        drawer.close();
      }
    });
  }

  document.addEventListener("click", (event) => {
    if (event.target.closest("[data-close-drawer]") && drawer) {
      drawer.close();
    }
  });

  // Live filter & search on dashboard
  const filterForm = document.getElementById("pipeline-filter-form");
  const tableContainer = document.getElementById("applications-table-container");
  if (filterForm && tableContainer) {
    let debounceTimer = null;
    const fetchTable = async () => {
      const params = new URLSearchParams(new FormData(filterForm));
      const query = params.toString();
      const targetUrl = filterForm.getAttribute("data-partial-url") + (query ? `?${query}` : "");
      try {
        const resp = await fetch(targetUrl, {
          headers: { "X-Requested-With": "fetch" },
        });
        if (resp.ok) {
          tableContainer.innerHTML = await resp.text();
          const newUrl = window.location.pathname + (query ? `?${query}` : "");
          window.history.replaceState({}, "", newUrl);
        }
      } catch (err) {
        // Fallback: allow normal form submission if fetch fails
      }
    };

    const searchInput = filterForm.querySelector("input[name='q']");
    const statusSelect = filterForm.querySelector("select[name='status']");
    if (searchInput) {
      searchInput.addEventListener("input", () => {
        clearTimeout(debounceTimer);
        debounceTimer = setTimeout(fetchTable, 200);
      });
    }
    if (statusSelect) {
      statusSelect.addEventListener("change", fetchTable);
    }
  }

  // Review queue AJAX resolution
  document.addEventListener("submit", async (event) => {
    const form = event.target.closest("form[data-review-form]");
    if (!form) return;

    event.preventDefault();
    const card = form.closest("[data-review-card]");
    const formData = new FormData(form);
    if (event.submitter && event.submitter.name) {
      formData.set(event.submitter.name, event.submitter.value);
    }

    try {
      const resp = await fetch(form.action, {
        method: "POST",
        body: formData,
        headers: { "X-Requested-With": "fetch" },
      });
      const data = await resp.json();
      if (resp.ok && data.ok) {
        if (card) card.remove();
        const badge = document.getElementById("nav-review-count");
        if (badge) {
          badge.textContent = String(data.remaining);
          if (data.remaining === 0) badge.style.display = "none";
        }
        if (data.remaining === 0) {
          const list = document.getElementById("review-list");
          if (list) {
            list.innerHTML =
              "<div class='panel empty-state'><h3>All caught up!</h3><p>No applications need manual review.</p></div>";
          }
        }
      } else {
        alert(data.error || "Failed to resolve review item.");
      }
    } catch (err) {
      form.submit();
    }
  });
})();
