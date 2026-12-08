export default {
  name: "X",
  data() { return { n: 0 }; },
  methods: { go() { this.$emit("x"); } },
  computed: { a: () => 1 },
};
