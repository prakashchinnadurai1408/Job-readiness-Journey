"""Exercise the actual admin form JavaScript against the persisted config contract."""
import json
from html.parser import HTMLParser
from pathlib import Path
import subprocess

from backend.ai.configuration import LLMConfig

HTML = (Path(__file__).resolve().parents[1] / "frontend/index.html").read_text()


class Controls(HTMLParser):
    def __init__(self):
        super().__init__()
        self.controls = {}
        self.options = {}
        self.select = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "id" in attrs:
            self.controls[attrs["id"]] = attrs
        if tag == "select":
            self.select = attrs.get("id")
            self.options[self.select] = []
        if tag == "option" and self.select:
            self.options[self.select].append(attrs.get("value"))

    def handle_endtag(self, tag):
        if tag == "select":
            self.select = None


def test_admin_form_choices_and_generated_payloads_match_database_contract():
    controls = Controls()
    controls.feed(HTML)
    assert controls.options["llm-primary-provider"] == ["gemini"]
    assert controls.options["llm-fallback-provider"] == ["gemini", "claude"]
    for prefix in ("primary", "fallback"):
        assert "readonly" in controls.controls[f"llm-{prefix}-ref"]

    section = HTML.split("// Admin credentials stay", 1)[1]
    script = section.split("\n", 1)[1].split("// Modals", 1)[0]
    harness = r"""
const assert = require('node:assert/strict');
const fields = new Map();
const document = {getElementById(id) {
  if (!fields.has(id)) fields.set(id, {
    value: '', checked: false, disabled: false, listeners: {},
    addEventListener(event, handler) { this.listeners[event] = handler; }
  });
  return fields.get(id);
}};
const window = {addEventListener() {}};
"""
    checks = r"""
llmField('primary-provider').value = 'claude';
llmField('primary-model').value = 'gemini-2.5-flash';
llmField('primary-ref').value = 'DATABASE_URL';
const primary = llmProvider('primary');
assert.equal(primary.provider, 'gemini');
assert.equal(primary.credential_ref, 'GEMINI_API_KEY');
const configs = [];
for (const provider of ['gemini', 'claude']) {
  llmField('fallback-provider').value = provider;
  llmField('fallback-model').value = provider + '-test';
  llmField('fallback-enabled').checked = true;
  llmField('fallback-provider').listeners.change();
  const fallback = llmProvider('fallback');
  assert.equal(llmField('fallback-ref').value, fallback.credential_ref);
  assert.equal(llmField('fallback-fields').disabled, false);
  configs.push({enabled: true, primary, fallback});
}
assert.throws(() => llmApply({enabled: true,
  primary: configs[1].fallback, fallback: null}), /invalid configuration/);
llmApply({enabled: false, primary, fallback: null});
assert.equal(llmField('fallback-fields').disabled, true);
assert.equal(llmField('fallback-ref').value, 'GEMINI_API_KEY');
console.log(JSON.stringify(configs));
"""
    result = subprocess.run(["node", "-e", harness + script + checks],
                            capture_output=True, text=True, check=True)
    for payload in json.loads(result.stdout):
        assert LLMConfig.model_validate(payload).model_dump() == payload
