import time

import pytest

from mediahub import browser_probe
from mediahub.browser_network import public_proxy
from mediahub.worker import friendly_error


@pytest.fixture(scope='module')
def controls_driver(tmp_path_factory):
    binary, executable = browser_probe.browser_tools()
    if not binary or not executable:
        pytest.skip('Matching Chromium and ChromeDriver required for control tests')
    root = tmp_path_factory.mktemp('controls')
    with public_proxy() as proxy, browser_probe.browser_session(binary, executable, proxy, root) as driver:
        driver.call('/url', {'url': 'data:text/html,<title>Player controls</title><body></body>'})
        deadline = time.monotonic() + 5
        while not driver.script('return Boolean(document.body)'):
            assert time.monotonic() < deadline
            time.sleep(.05)
        yield driver


def show(driver, overlay, button_style='', before=''):
    return driver.script('''
      document.body.innerHTML=arguments[0]; window.__clicks=0;
      const button=document.querySelector('button');
      button.onclick=e=>{if(e.isTrusted)window.__clicks++};
      return button;
    ''', '<style>.layer{position:fixed;inset:0;z-index:2147483647;background:transparent}</style>' + before +
       f'<button style="position:absolute;top:100px;left:100px;{button_style}">Play</button>' + overlay)


@pytest.mark.parametrize('overlay', [
    '<div class="layer" style="background:white"></div>',
    '<div class="layer" style="background:black"></div>',
    '<div class="layer" style="background:red"></div>',
    '<div class="layer">Confirm to continue</div>',
    '<div class="layer" role="dialog"></div>',
    '<div class="layer" aria-modal="true"></div>',
    '<form><div class="layer ad-overlay"></div></form>',
    '<section id="consent"><div class="layer"></div></section>',
    '<div class="layer" style="width:180px;height:180px"></div>',
    '<style>.layer::before{content:"Consent"}</style><div class="layer"></div>',
])
def test_unrecognised_or_protected_layers_are_not_cleared(controls_driver, overlay):
    driver = controls_driver
    control = show(driver, overlay)
    result = driver.script(browser_probe.CLEAR_OVERLAY, control)
    assert result['cleared'] == 0
    assert driver.script('return window.__clicks') == 0


def test_multiple_transparent_layers_allow_a_real_click(controls_driver):
    driver = controls_driver
    control = show(driver, '<div class="layer"></div>' * 4)
    state = {'video': None, 'button': control, 'loaded': False}
    assert browser_probe.press_play(driver, state) is None
    assert driver.script('return window.__clicks') == 1


def test_scroll_and_shadow_control_hit_testing(controls_driver):
    driver = controls_driver
    show(driver, '', before='<div style="height:1900px"></div>')
    control = driver.script('''
      document.querySelector('button').remove();
      const host=document.createElement('section');document.body.append(host);
      host.attachShadow({mode:'open'}).innerHTML=`<button>Play</button>
        <div style="position:fixed;inset:0;z-index:2147483647;background:transparent"></div>`;
      const button=host.shadowRoot.querySelector('button');
      button.onclick=e=>{if(e.isTrusted)window.__clicks++};return button;
    ''')
    assert browser_probe.press_play(driver, {'video': None, 'button': control, 'loaded': False}) is None
    assert driver.script('return window.__clicks') == 1


def test_player_container_is_not_removed(controls_driver):
    driver = controls_driver
    control = show(driver, '')
    driver.script('''
      const parent=document.createElement('div');parent.className='ad-overlay layer';
      document.body.append(parent);parent.append(arguments[0]);
    ''', control)
    assert driver.script(browser_probe.CLEAR_OVERLAY, control)['cleared'] == 0
    assert driver.script('return getComputedStyle(arguments[0].parentElement).display', control) != 'none'


def test_popup_guard_accepts_library_redefinition(controls_driver):
    driver = controls_driver
    result = driver.script('''
      const old=window.open;
      Object.defineProperty(window,'open',{value:(...args)=>old(...args),configurable:true,writable:true});
      window.open=window.open.bind(window);
      const before=window.__mediaHubBlocked;
      const value=window.open('about:blank');
      return {blocked:window.__mediaHubBlocked-before,value};
    ''')
    assert result == {'blocked': 1, 'value': None}
    control = show(driver, '')
    driver.script('window.open=()=>{window.__unexpectedPopup=true}')
    browser_probe.press_play(driver, {'video': None, 'button': control, 'loaded': False})
    assert driver.script('window.open("about:blank");return Boolean(window.__unexpectedPopup)') is False
    assert len(driver.call('/window/handles', method='GET')) == 1


def test_blocked_play_has_specific_error():
    message = friendly_error('ERROR: Browser could not activate Play: another element kept covering the control.')
    assert 'blocking Play' in message and 'Diagnostics' in message


def test_logo_over_centre_uses_exposed_button_without_hiding_image(controls_driver):
    driver = controls_driver
    control = show(driver, '<img alt="" draggable="false" style="position:absolute;left:170px;top:110px;width:60px;height:40px;z-index:99999" src="data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22/%3E">', button_style='width:200px;height:60px;')
    assert browser_probe.press_play(driver, {'video':None,'button':control,'loaded':False}) is None
    assert driver.script('return window.__clicks') == 1
    assert driver.script('return getComputedStyle(document.querySelector("img")).display') != 'none'


def test_partial_dialog_does_not_use_uncovered_corners(controls_driver):
    driver = controls_driver
    control = show(driver, '<div role="dialog" style="position:absolute;left:170px;top:110px;width:60px;height:40px;z-index:99999">Confirm</div>', button_style='width:200px;height:60px;')
    assert driver.script(browser_probe.CLEAR_OVERLAY, control)['point'] is None


def test_unlabelled_poster_is_not_clicked_on_unrelated_sites(controls_driver):
    driver = controls_driver
    driver.script('''document.body.innerHTML='<main jsaction="click:VBI3xc" style="width:500px;height:280px"><div class="fWUOAc"></div><div class="ppVepb"></div></main>';''')
    state = driver.script(browser_probe.INSPECT)
    assert state['button'] is None and state['playerKind'] == 'none'


def test_theme_server_controls_exclude_forms_ads_and_other_language(controls_driver):
    driver = controls_driver
    driver.script('''document.body.innerHTML=`<div class="gov-multipart" data-type="sub">
      <span class="gov-the-embed active" data-index="0">HD 1</span><span class="gov-the-embed" data-index="1">HD 2</span></div>
      <div class="gov-multipart" data-type="dub"><span class="gov-the-embed" data-index="2">Dub</span></div>
      <form><div class="gov-multipart"><span class="gov-the-embed" data-index="3">Form</span></div></form>
      <div class="ad-container gov-multipart"><span class="gov-the-embed" data-index="4">Advert</span></div>`;''')
    state = driver.script(browser_probe.INSPECT)
    assert [server['label'] for server in state['servers']] == ['HD 2']
    assert len(state['activeServers']) == 1
    assert state['servers'][0]['key'] not in state['activeServers']


@pytest.mark.parametrize('covered', [False, True])
def test_native_server_select_uses_change_event_and_respects_overlay(controls_driver, covered):
    driver = controls_driver
    driver.script('''document.body.innerHTML=`<select class="mirror"><option value="1">HD 1</option><option value="2">HD 2</option></select>`;
      window.__changed=false;document.querySelector('select').onchange=e=>window.__changed=e.type==='change';''')
    if covered:
        driver.script('''const overlay=document.createElement('div');overlay.setAttribute('role','dialog');overlay.style='position:fixed;inset:0;z-index:9999;background:white';document.body.append(overlay);''')
    state = driver.script(browser_probe.INSPECT)
    assert len(state['servers']) == 1
    result = browser_probe.choose_server(driver, state, state['servers'][0])
    assert result == ('element click intercepted' if covered else None)
    assert driver.script('return window.__changed') == (not covered)


def test_no_player_and_player_without_video_have_distinct_advice():
    assert 'No video or recognised Play control' in friendly_error('ERROR: Browser found no reusable video. No recognised player controls during discovery; tried 2 alternative servers.')
    assert 'video did not load' in friendly_error('ERROR: Browser found no reusable video. Player controls were found, but no video appeared; tried 2 alternative servers.')
    assert '5-minute clips / 32 MB' in friendly_error('ERROR: Browser found no reusable video. A browser-only stream loaded without a reusable manifest or complete media file.')
