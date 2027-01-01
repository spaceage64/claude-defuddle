-- podcasts_transcript.applescript — Apple Podcasts (macOS) loads an episode's transcript when its
-- Transcript link is pressed; defuddle has the app do that in the background, through the
-- accessibility interface (System Events), and then puts the app back as it was. defuddle runs it as
--     osascript podcasts_transcript.applescript MODE [ARG]
-- Modes:
--   state: whether Podcasts runs, whether it is hidden, the frontmost app and Podcasts' window
--     title, one per line
--   open LINK: the episode page opened in the background (launched hidden when Podcasts isn't
--     running); prints its window title once it changed (or after 15 s)
--   press: the page scrolled until its Transcript link exists, and the link pressed: 'pressed'
--   back: Podcasts' Back button pressed; prints the window title after it
--   hide, show, activate, quit: Podcasts hidden, shown again, brought to the front, quit;
--   focus APP: that app in front again
-- Podcasts builds a page's parts only once they are on screen, so the link (near the end of the
-- page) needs the page scrolled first. The page's scroller and the Back button are looked up where
-- they sit (fast); when Podcasts' layout moved them, by walking the window's elements (slower).
-- Each question to the app takes ~50 ms, so the link is looked for with one question per level
-- (all buttons' descriptions at once), and whether Podcasts runs is asked without System Events
-- (whose 'exists process' takes 6 s when it doesn't).

on title_()
	tell application "System Events" to tell process "Podcasts"
		try
			return name of window 1
		on error
			return ""
		end try
	end tell
end title_

-- The window's title once it is no longer t0 (a page change has happened), checked every 0.15 s
-- for up to 15 s, so a slow machine is waited for and a fast one isn't
on changed_(t0)
	repeat 100 times
		set t to my title_()
		if t is not "" and t is not t0 then return t
		delay 0.15
	end repeat
	return my title_()
end changed_

-- Whether g can scroll (at a page's end it can only scroll up)
on scrolls(g)
	tell application "System Events" to set a to name of actions of g
	return a contains "AXScrollDownByPage" or a contains "AXScrollUpByPage"
end scrolls

-- Podcasts' groups the size of its window that can scroll, from the outside in
on scrollers()
	tell application "System Events" to tell process "Podcasts"
		set w to window 1
		set ws to size of w
		repeat 10 times
			try
				set g to UI element 1 of UI element 1 of UI element 1 of UI element 1 of UI element 1 of UI element 1 of UI element 2 of UI element 1 of UI element 1 of UI element 2 of UI element 1 of UI element 1 of w
				if (size of g) = ws and my scrolls(g) then return {g}
			end try
			delay 0.3
		end repeat
		set found to {}
		set level to {w}
		repeat 16 times
			set nextLevel to {}
			repeat with node in level
				set kids to UI elements of node
				repeat with k in kids
					try
						if role of k is "AXGroup" and (size of k) = ws then
							set end of nextLevel to contents of k
							if my scrolls(k) then set end of found to contents of k
						end if
					end try
				end repeat
			end repeat
			if nextLevel is {} then exit repeat
			set level to nextLevel
		end repeat
		return found
	end tell
end scrollers

-- The path (a list of indices) to the first item of nested list l that is a text starting with
-- "Transcript,", or missing value
on hitPath(l, prefix)
	repeat with i from 1 to count of l
		set x to item i of l
		if class of x is list then
			set p to hitPath(x, prefix & {i})
			if p is not missing value then return p
		else if class of x is text and x starts with "Transcript," then
			return prefix & {i}
		end if
	end repeat
	return missing value
end hitPath

-- The buttons' descriptions d levels below g, as nested lists: one question to the app per level
-- (asking each element on its own takes ~50 ms an element)
on descriptions(g, d)
	tell application "System Events"
		if d = 1 then return description of buttons of g
		if d = 2 then return description of buttons of UI elements of g
		if d = 3 then return description of buttons of UI elements of UI elements of g
		if d = 4 then return description of buttons of UI elements of UI elements of UI elements of g
		if d = 5 then return description of buttons of UI elements of UI elements of UI elements of UI elements of g
		return description of buttons of UI elements of UI elements of UI elements of UI elements of UI elements of g
	end tell
end descriptions

-- The Transcript link below g (pressed), or false; it sits 4 levels below the page's scroller
on pressLink(g)
	repeat with d in {4, 3, 5, 2, 6, 1}
		try
			set p to hitPath(descriptions(g, contents of d), {})
			if p is not missing value then
				-- the indices read outside System Events' tell, where 'item' means its disk items
				set last_ to item -1 of p
				set e to g
				repeat with i in items 1 thru -2 of p
					set i to contents of i
					tell application "System Events" to set e to UI element i of e
				end repeat
				tell application "System Events" to perform action "AXPress" of button last_ of e
				return true
			end if
		end try
	end repeat
	return false
end pressLink

on press_()
	repeat with g_ in scrollers()
		set g to contents of g_
		repeat 12 times
			if pressLink(g) then return "pressed"
			-- at the page's end the action is gone: the link may still be drawing, so it is looked for
			-- a little longer (up to 3 s) before giving up
			tell application "System Events" to set atEnd_ to (name of actions of g) does not contain "AXScrollDownByPage"
			if atEnd_ then
				repeat 15 times
					delay 0.2
					if pressLink(g) then return "pressed"
				end repeat
				exit repeat
			end if
			tell application "System Events" to perform action "AXScrollDownByPage" of g
			delay 0.2
		end repeat
	end repeat
	return "no link"
end press_

on back_()
	tell application "System Events" to tell process "Podcasts"
		set w to window 1
		set t0 to name of w
		try
			set b to UI element 1 of UI element 2 of w
			if description of b is "Back" then
				perform action "AXPress" of b
				return my changed_(t0)
			end if
		end try
		set c to entire contents of w
		repeat with e in c
			try
				if role of e is "AXButton" and (description of e) is "Back" then
					perform action "AXPress" of e
					return my changed_(t0)
				end if
			end try
		end repeat
	end tell
	return "no Back"
end back_

on run argv
	set mode to item 1 of argv
	if mode is "state" then
		set running_ to application id "com.apple.podcasts" is running
		tell application "System Events"
			set hidden_ to false
			if running_ then set hidden_ to not (visible of process "Podcasts")
			set front_ to name of first process whose frontmost is true
		end tell
		set t to ""
		if running_ then set t to title_()
		return (running_ as text) & linefeed & (hidden_ as text) & linefeed & front_ & linefeed & t
	else if mode is "open" then
		set running_ to application id "com.apple.podcasts" is running
		set t0 to ""
		if running_ then set t0 to title_()
		if running_ then
			do shell script "open -g " & quoted form of (item 2 of argv)
		else
			do shell script "open -g -j " & quoted form of (item 2 of argv)
		end if
		repeat 50 times
			delay 0.3
			set t to title_()
			if t is not "" and t is not "Podcasts" and t is not t0 then exit repeat
		end repeat
		return title_()
	else if mode is "press" then
		return press_()
	else if mode is "back" then
		return back_()
	else if mode is "hide" then
		tell application "System Events" to set visible of process "Podcasts" to false
	else if mode is "show" then
		tell application "System Events" to set visible of process "Podcasts" to true
	else if mode is "activate" then
		tell application "Podcasts" to activate
	else if mode is "quit" then
		tell application "Podcasts" to quit
	else if mode is "focus" then
		tell application "System Events" to set frontmost of process (item 2 of argv) to true
	end if
	return ""
end run
