function showQuery() {
  const params = new URLSearchParams(window.location.search);
  const q = params.get("q") || "";
  document.getElementById("query").innerHTML = "You searched for <b>" + q + "</b>";
}

showQuery();
