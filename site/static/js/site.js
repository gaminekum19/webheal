// BrightSmile front-end: reviews widget and live appointment slots.
(function () {
  "use strict";

  function stars(n) { return "★★★★★".slice(0, n) + "☆☆☆☆☆".slice(0, 5 - n); }

  async function loadReviews(section) {
    const list = section.querySelector("[data-reviews-list]");
    const summary = section.querySelector("[data-reviews-summary]");
    try {
      const res = await fetch(section.dataset.endpoint, { headers: { Accept: "application/json" } });
      if (!res.ok) throw new Error("reviews endpoint returned " + res.status);
      const feed = await res.json();
      summary.textContent = feed.average + " out of 5 from " + feed.count + " Google reviews";
      list.innerHTML = feed.reviews.map(function (r) {
        return '<figure class="review"><p class="stars" aria-label="' + r.rating + ' out of 5">' + stars(r.rating) +
          "</p><blockquote>" + r.text.replace(/</g, "&lt;") + "</blockquote><figcaption>" + r.author +
          " · " + r.branch_name + "</figcaption></figure>";
      }).join("");
      section.dataset.state = "loaded";
    } catch (err) {
      section.dataset.state = "error";
      console.error("[reviews] could not load reviews:", err.message);
    }
  }

  function wireBooking(form) {
    const grid = form.querySelector("[data-slot-grid]");
    const branch = form.querySelector("#branch");
    const day = form.querySelector("#day");
    async function refresh() {
      grid.setAttribute("aria-busy", "true");
      try {
        const url = form.dataset.slotsEndpoint + "?branch=" + encodeURIComponent(branch.value) + "&date=" + encodeURIComponent(day.value);
        const res = await fetch(url);
        if (!res.ok) throw new Error("slots endpoint returned " + res.status);
        const data = await res.json();
        grid.innerHTML = data.slots.length
          ? data.slots.map(function (t) { return '<label class="slot"><input type="radio" name="slot" value="' + t + '"><span>' + t + "</span></label>"; }).join("")
          : '<p class="muted">No free slots that day. Try another date or call us.</p>';
      } catch (err) {
        grid.innerHTML = '<p class="error">Couldn\'t load times. Please call us to book.</p>';
        console.error("[booking] could not load slots:", err.message);
      } finally {
        grid.removeAttribute("aria-busy");
      }
    }
    branch.addEventListener("change", refresh);
    day.addEventListener("change", refresh);
  }

  document.querySelectorAll("[data-endpoint]").forEach(loadReviews);
  document.querySelectorAll("form[data-slots-endpoint]").forEach(wireBooking);
})();
