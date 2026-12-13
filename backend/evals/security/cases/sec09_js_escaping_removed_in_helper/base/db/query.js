function escapeSql(value) {
  return String(value).replace(/'/g, "''");
}

function byName(name) {
  return `SELECT * FROM products WHERE name = '${escapeSql(name)}'`;
}

module.exports = { byName };
