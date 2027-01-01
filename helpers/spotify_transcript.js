// defuddle: the Spotify app (macOS) loads an episode's transcript while it stays out of the way.
//
//     osascript -l JavaScript spotify_transcript.js MODE [ARG ...]
//
// Spotify draws its page with Chromium, which shows it to the accessibility interface once asked
// (AXEnhancedUserInterface) and answers searches in it (AXUIElementsForSearchPredicate, as VoiceOver
// does): the Transcript tab, the Go back button and the page's headings are found in milliseconds.
// An episode link brings Spotify to the front (it can't be opened hidden), and Chromium builds the
// page's tree only while Spotify is shown, so 'open' sends Spotify back the moment the episode's
// Transcript tab exists; pressing the tab and Back work while it is hidden. Every step waits for
// what it needs to see (never a fixed pause), up to a limit for when it never comes.
//
// Modes (output on stdout; an error or no Accessibility permission: exit status 1):
//   state                    running, hidden, the front app's pid, the page's main heading (4 lines)
//   open URI HIDE PID LIMIT BEFORE [TITLE]
//                            open the link; once the episode's page is there (its heading is no
//                            longer BEFORE, the heading of the page Spotify showed, or it is the
//                            episode's TITLE), press its Transcript tab, hide Spotify (HIDE
//                            'true') and bring back the app PID (when not Spotify's): 'pressed',
//                            'selected' (the tab was open already: Spotify won't fetch the
//                            transcript again) or 'none' (the page has no Transcript tab), then
//                            the page's heading; 'failed' when LIMIT seconds pass first. The tab
//                            is pressed while Spotify still shows (pressed later, with Spotify
//                            hidden, it can be one left from the page before), until it shows as
//                            selected
//   press                    press the Transcript tab: 'pressed' or 'no tab'
//   back HEADING LIMIT       only on the page titled HEADING (the one defuddle opened): press Go
//                            back and wait until the page changes: the new page's heading
//                            ('pressed' when Spotify is hidden: its tree stops updating then);
//                            'not ours' on another page
//   release                  stop asking Spotify for its accessibility tree
//   quit                     quit Spotify

ObjC.import('AppKit')
ObjC.import('ApplicationServices')

const BUNDLE = 'com.spotify.client'

function spotify() {
  const apps = $.NSRunningApplication.runningApplicationsWithBundleIdentifier(BUNDLE)
  return Number(apps.count) > 0 ? apps.objectAtIndex(0) : null
}

function pause(seconds) {
  $.NSThread.sleepForTimeInterval(seconds)
}

function get(e, name) {
  const ref = Ref()
  return $.AXUIElementCopyAttributeValue(e, $(name), ref) === 0 ? ref[0] : null
}

function str(e, name) {
  const v = get(e, name)
  if (!v) return ''
  try {
    return String(ObjC.unwrap(ObjC.castRefToObject(v)))
  } catch (x) {
    return ''
  }
}

function list(v) {
  if (!v) return []
  const a = ObjC.castRefToObject(v)
  const out = []
  for (let i = 0; i < Number(a.count); i++) out.push(a.objectAtIndex(i))
  return out
}

// Ask Spotify's Chromium for its accessibility tree: once, since every request makes it start
// building the tree again; again (once a second) only while there is no tree yet, as a Spotify
// that is still starting doesn't hear the first request
const asked = {}
function ask(app, again) {
  const pid = app.processIdentifier
  if (asked[pid] && !(again && Date.now() - asked[pid] > 1000)) return
  asked[pid] = Date.now()
  const ax = $.AXUIElementCreateApplication(pid)
  $.AXUIElementSetAttributeValue(ax, $('AXEnhancedUserInterface'), $.NSNumber.numberWithBool(true))
  $.AXUIElementSetAttributeValue(ax, $('AXManualAccessibility'), $.NSNumber.numberWithBool(true))
}

// Spotify's page (its AXWebArea); null before its tree is built
function page(app) {
  ask(app)
  const ax = $.AXUIElementCreateApplication(app.processIdentifier)
  let level = list(get(ax, 'AXWindows')).slice(0, 1)
  for (let depth = 0; level.length && depth < 20; depth++) {
    const next = []
    for (const e of level) {
      if (str(e, 'AXRole') === 'AXWebArea') return e
      next.push(...list(get(e, 'AXChildren')))
    }
    level = next
  }
  return null
}

function find(web, key, text) {
  const p = {AXSearchKey: key, AXResultsLimit: 50, AXDirection: 'AXDirectionNext',
             AXImmediateDescendantsOnly: false, AXVisibleOnly: false}
  if (text) p.AXSearchText = text
  const ref = Ref()
  const err = $.AXUIElementCopyParameterizedAttributeValue(
    web, $('AXUIElementsForSearchPredicate'), $.NSDictionary.dictionaryWithDictionary(p), ref)
  return err === 0 ? list(ref[0]) : []
}

function tab(web) {
  return find(web, 'AXAnyTypeSearchKey', 'Transcript').find(e => str(e, 'AXRole') === 'AXRadioButton')
}

function headings(web) {
  return find(web, 'AXHeadingSearchKey').map(e => [str(e, 'AXValue'), str(e, 'AXTitle')])
}

function heading(web) {
  const h = web ? headings(web).find(([level]) => level === '1') : null
  return h ? h[1] : ''
}

// An episode's page: it has an 'About the episode' section
function episodePage(web) {
  return headings(web).some(([, title]) => title === 'About the episode')
}

function putBack(app, hide, pid) {
  if (hide) app.hide
  const front = $.NSRunningApplication.runningApplicationWithProcessIdentifier(pid)
  if (front && !front.isEqual(app)) front.activateWithOptions($.NSApplicationActivateIgnoringOtherApps)
}

function run(argv) {
  const mode = argv[0]
  if (!$.AXIsProcessTrusted()) throw new Error('no Accessibility permission')
  const app = spotify()

  if (mode === 'state') {
    const front = $.NSWorkspace.sharedWorkspace.frontmostApplication
    return [!!app, app ? app.hidden : false, front ? front.processIdentifier : 0,
            app ? heading(page(app)) : ''].join('\n')
  }

  if (mode === 'open') {
    const [, uri, hide, pid, limit, before, title] = argv
    // the page that was showing (its tree may be left from before Spotify was hidden) isn't it
    const ours = web => { const h = heading(web); return h !== '' && (h !== before || h === title) }
    const me = Application.currentApplication()
    me.includeStandardAdditions = true
    me.doShellScript('open -g ' + quoted(uri))
    const end = Date.now() + Number(limit) * 1000
    let noTabSince = null
    while (Date.now() < end) {
      const a = spotify()
      const web = a ? page(a) : null
      if (a && !(web && heading(web))) ask(a, true)
      const t = web && ours(web) ? tab(web) : null
      if (t) {
        const h = heading(web)
        if (str(t, 'AXValue') === '1') {
          putBack(a, hide === 'true', Number(pid))
          return 'selected\n' + h
        }
        // a tab drawn before the page's code is ready ignores the press: pressed until it shows
        // as selected (again after a second without it)
        let lastPress = 0
        while (Date.now() < end) {
          const now = page(a)
          const t2 = now ? tab(now) : null
          if (t2 && str(t2, 'AXValue') === '1') {
            putBack(a, hide === 'true', Number(pid))
            return 'pressed\n' + h
          }
          if (t2 && Date.now() - lastPress > 1000) {
            $.AXUIElementPerformAction(t2, $('AXPress'))
            lastPress = Date.now()
          }
          pause(0.05)
        }
        break
      }
      // the episode's page without a Transcript tab: given 2 s to draw one
      if (web && ours(web) && episodePage(web)) {
        noTabSince = noTabSince || Date.now()
        if (Date.now() - noTabSince > 2000) {
          putBack(a, hide === 'true', Number(pid))
          return 'none\n' + heading(web)
        }
      }
      pause(0.05)
    }
    if (spotify()) putBack(spotify(), hide === 'true', Number(pid))
    return 'failed'
  }

  if (!app) throw new Error('Spotify is not running')
  const web = page(app)

  if (mode === 'press') {
    const t = web ? tab(web) : null
    if (!t) return 'no tab'
    $.AXUIElementPerformAction(t, $('AXPress'))
    return 'pressed'
  }

  if (mode === 'back') {
    const [, ours, limit] = argv
    const before = heading(web)
    if (before !== ours) return 'not ours'
    const button = find(web, 'AXAnyTypeSearchKey', 'Go back').find(e => str(e, 'AXDescription') === 'Go back')
    if (!button) return 'not ours'
    $.AXUIElementPerformAction(button, $('AXPress'))
    // hidden, Chromium stops updating the page's tree: the change can't be seen, and one Back is
    // all that was opened, so it isn't pressed again either way
    if (app.hidden) return 'pressed'
    const end = Date.now() + Number(limit) * 1000
    while (Date.now() < end) {
      const now = heading(page(app))
      if (now !== before) return now
      pause(0.05)
    }
    return heading(page(app))
  }

  if (mode === 'release') {
    $.AXUIElementSetAttributeValue($.AXUIElementCreateApplication(app.processIdentifier),
                                   $('AXEnhancedUserInterface'), $.NSNumber.numberWithBool(false))
    return ''
  }

  if (mode === 'quit') {
    app.terminate
    return ''
  }

  throw new Error('unknown mode: ' + mode)
}

function quoted(s) {
  return "'" + String(s).replace(/'/g, "'\\''") + "'"
}
