"""Exercise the isolated page controller against offline Chromium fixtures."""

import os
from pathlib import Path

import pytest


def test_composer_detection_and_remount():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as pw:
        executable = os.getenv("CHROMIUM_PATH", pw.chromium.executable_path)
        if not Path(executable).is_file():
            pytest.skip("Install Chromium or set CHROMIUM_PATH")
        browser = pw.chromium.launch(executable_path=executable)
        page = browser.new_page()
        page.set_content("""
            <form>
              <textarea hidden placeholder="Inactive"></textarea>
              <div id="composer-background"><div id="prompt-textarea"></div></div>
              <input type="file" multiple>
              <span id="filename"></span>
              <button type="button" data-testid="send-button">Send</button>
            </form>
        """)
        page.add_script_tag(path="web_import/page.js")
        page.evaluate("""async () => {
            const wrapper = document.querySelector('#prompt-textarea');
            const mount = () => {
                wrapper.innerHTML = '<div contenteditable="true"><p><br></p></div>';
            };
            setTimeout(mount, 50);
            await continuity('ready', {url:location.href, label:'Test'});
            document.querySelector('input').onchange = event => {
                mount();
                document.querySelector('#filename').textContent = event.target.files[0].name;
            };
            await continuity('chunk', btoa('[]'));
            await continuity('file', {name:'chat.json', type:'application/json', size:2});
            await continuity('prepare', {url:location.href, prompt:'Hello Receipt1', marker:'Receipt1'});
        }""")
        assert page.locator("[contenteditable]").inner_text() == "Hello Receipt1"
        inspect = '() => continuity("inspect", location.href).catch(e => e.message)'
        assert "unsent draft" in page.evaluate(inspect)
        page.set_content('<form><textarea placeholder="Chat"></textarea></form>')
        assert "Empty composer (textarea)" in page.evaluate(inspect)
        page.set_content("""
            <div data-type="unified-composer">
              <textarea disabled></textarea>
              <div role="textbox" contenteditable="plaintext-only"><br></div>
            </div>
        """)
        assert "Empty composer (rich text)" in page.evaluate(inspect)
        page.set_content(
            '<form><textarea placeholder="A"></textarea><textarea placeholder="B"></textarea></form>'
        )
        assert "Multiple chat editors" in page.evaluate(inspect)
        page.set_content('<form><textarea id="prompt-textarea" readonly></textarea></form>')
        assert "No writable chat composer" in page.evaluate(inspect)
        browser.close()
