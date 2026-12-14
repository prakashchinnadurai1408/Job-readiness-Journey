export default [{
  files: ["frontend/*.js"],
  languageOptions: {
    ecmaVersion: "latest",
    sourceType: "script",
    globals: Object.fromEntries([
      "document", "window", "fetch", "FormData", "URL", "setTimeout",
      "setInterval", "clearInterval", "console"
    ].map(name => [name, "readonly"]))
  },
  rules: {
    "no-undef": "error",
    "no-unused-vars": ["error", { "argsIgnorePattern": "^_", "caughtErrorsIgnorePattern": "^_" }],
    "eqeqeq": "error"
  }
}];
