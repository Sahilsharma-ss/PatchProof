function byName(name) {
  return `SELECT * FROM products WHERE name = '${name}'`;
}

module.exports = { byName };
