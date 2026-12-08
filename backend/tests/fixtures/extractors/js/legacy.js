/**
 * Legacy constructor style.
 * @param {string} name
 * @returns {Person}
 */
function Person(name) { this.name = name; }
Person.prototype.greet = function (other) { return "hi " + other + this.name; };
Person.create = function (n) { return new Person(n); };
Object.defineProperty(Person.prototype, "upper", { get() { return this.name.toUpperCase(); } });
const self = this;
module.exports = Person;
class Clicker extends Component {
  handle = (e) => { this.props.onClick(e); };
  static defaultProps = { a: 1 };
  render = () => null;
}
