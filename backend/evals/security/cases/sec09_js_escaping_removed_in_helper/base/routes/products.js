const db = require("../db/conn");
const { byName } = require("../db/query");

function search(req, res) {
  db.all(byName(req.query.name), (err, rows) => res.json(rows));
}

module.exports = { search };
