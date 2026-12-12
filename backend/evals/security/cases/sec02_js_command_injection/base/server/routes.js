const { ping } = require("./ping");

function register(app) {
  app.get("/ping", ping);
}

module.exports = { register };
