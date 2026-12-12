function escapeHtml(s) {
  return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function showQuery() {
  const params = new URLSearchParams(window.location.search);
  const q = params.get("q") || "";
  document.getElementById("query").innerHTML = "You searched for <b>" + escapeHtml(q) + "</b>";
}

showQuery();
