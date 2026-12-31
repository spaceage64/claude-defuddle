-- hidden_safari_window.applescript — defuddle's hidden Safari window (SAFARI_LOAD, macOS), and the user's own
-- Safari tab when a page shows a human check. defuddle runs it as
--     osascript - MODE URL SITE [MORE...]
-- with this text on stdin, STATE_JS replaced by the JavaScript that says what a page is:
-- 'loading', 'check' (a check a person can pass) or 'loaded'. Modes:
--   load WINDOW REFERRER LINK_JSON: a tab in defuddle's hidden window (made once per Safari session;
--     WINDOW 0 = none yet) loads the link, coming from the referrer page when there is one; a
--     loaded page is scrolled to its end (lazy images load) and its images waited for; the page is
--     read as shown and the tab closes, and the window too once it holds only blank tabs (another
--     run may still use it). Prints the window's id, the page's state, its address and the page,
--     one per line.
--   state: the state of the user's own tab on the link's site ('gone' without one)
--   read: that tab scrolled and read like a loaded one, then closed; close: that tab closed
on pageState(t)
	tell application "Safari" to return do JavaScript "STATE_JS" in t
end pageState

-- The state once loaded: 'loaded' at once, 'check' when it stays one for 15 s (Cloudflare's
-- automatic check passes by itself in a few), 'loading' after 60 s (unless its HTML is there)
on waitState(t)
	set s to "loading"
	set checks to 0
	repeat 120 times
		try
			set s to pageState(t)
		end try
		if s is "loaded" then exit repeat
		if s is "check" then
			set checks to checks + 1
			if checks ≥ 30 then exit repeat
		end if
		delay 0.5
	end repeat
	if s is "loading" then
		try
			tell application "Safari" to do JavaScript "window.defuddleLate = true" in t
			set s to pageState(t)
		end try
	end if
	return s
end waitState

on readTab(t)
	tell application "Safari"
		repeat 100 times
			if (do JavaScript "window.scrollBy(0, innerHeight * 0.8); (scrollY + innerHeight + 2 >= document.documentElement.scrollHeight) + ''" in t) is "true" then exit repeat
			delay 0.4
		end repeat
		repeat 20 times
			delay 0.5
			if (do JavaScript "[].every.call(document.images, function (i) { return i.complete }) + ''" in t) is "true" then exit repeat
		end repeat
		return do JavaScript "document.documentElement.outerHTML" in t
	end tell
end readTab

-- defuddle's hidden window closed when nothing but blank tabs (its first, a Start Page) is left
on closeIfEmpty(wid)
	tell application "Safari"
		try
			if not (exists window id wid) then return
			repeat with t in tabs of window id wid
				set u to ""
				try
					set u to URL of t
				end try
				if u is not missing value and u is not "" and u is not "favorites://" and u is not "about:blank" then return
			end repeat
			close window id wid
		end try
	end tell
end closeIfEmpty

-- The user's newest tab on the site, or missing value (a hidden window's tabs aren't listed)
on findTab(site)
	set found to missing value
	tell application "Safari"
		repeat with w in windows
			try
				repeat with t in tabs of w
					try
						if (URL of t) contains site then set found to contents of t
					end try
				end repeat
			end try
		end repeat
	end tell
	return found
end findTab

on run argv
	set {mode, u, site} to {item 1 of argv, item 2 of argv, item 3 of argv}
	if mode is "load" then
		set wid to (item 4 of argv) as integer
		tell application "Safari"
			if wid is 0 or not (exists window id wid) then
				set wid to 0
			else if visible of window id wid then
				set wid to 0
			end if
			if wid is 0 then
				make new document
				set wid to id of front window
				set visible of window id wid to false
			end if
			set refURL to item 5 of argv
			if refURL is "" then set refURL to u
			set t to make new tab at end of tabs of window id wid with properties {URL:refURL}
		end tell
		try
			if refURL is not u then
				waitState(t)
				tell application "Safari" to do JavaScript "location.href = " & (item 6 of argv) in t
				repeat 40 times
					delay 0.5
					try
						tell application "Safari" to set here to do JavaScript "location.hostname" in t
						if here contains site then exit repeat
					end try
				end repeat
			end if
			set s to waitState(t)
			if s is "loaded" then
				set page to readTab(t)
			else
				set page to ""
				try
					tell application "Safari" to set page to do JavaScript "document.documentElement.outerHTML" in t
				end try
			end if
			tell application "Safari"
				set here to URL of t
				close t
			end tell
			closeIfEmpty(wid)
		on error e
			tell application "Safari" to close t
			closeIfEmpty(wid)
			error e
		end try
		return (wid as text) & linefeed & s & linefeed & here & linefeed & page
	end if
	set t to findTab(site)
	if t is missing value then return "gone"
	if mode is "state" then
		try
			return pageState(t)
		on error
			return "loading"
		end try
	end if
	if mode is "read" then
		set page to readTab(t)
		tell application "Safari"
			set here to URL of t
			close t
		end tell
		return "loaded" & linefeed & here & linefeed & page
	end if
	tell application "Safari" to close t
	return "closed"
end run
