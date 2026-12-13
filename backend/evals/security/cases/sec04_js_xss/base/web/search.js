function showQuery() {
  const params = new URLSearchParams(window.location.search);
  const q = params.get("q") || "";
  document.getElementById("query").textContent = q;
}

showQuery();
