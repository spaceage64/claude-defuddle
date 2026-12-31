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

on title_()
	tell application "System Events" to tell process "Podcasts"
		try
			return name of window 1
		on error
			return ""
		end try
	end tell
end title_

-- Podcasts' groups the size of its window that can scroll, from the outside in
on scrollers()
	tell application "System Events" to tell process "Podcasts"
		set w to window 1
		set ws to size of w
		try
			set g to UI element 1 of UI element 1 of UI element 1 of UI element 1 of UI element 1 of UI element 1 of UI element 2 of UI element 1 of UI element 1 of UI element 2 of UI element 1 of UI element 1 of w
			if (size of g) = ws and (name of actions of g) contains "AXScrollDownByPage" then return {g}
		end try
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
							if (name of actions of k) contains "AXScrollDownByPage" then set end of found to contents of k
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

-- The Transcript link among g's elements (pressed), or false
on pressLink(g)
	tell application "System Events" to tell process "Podcasts"
		set c to entire contents of g
		repeat with e in c
			try
				if role of e is "AXButton" and (description of e) starts with "Transcript," then
					perform action "AXPress" of e
					return true
				end if
			end try
		end repeat
	end tell
	return false
end pressLink

on press_()
	repeat with g in scrollers()
		repeat 8 times
			if pressLink(g) then return "pressed"
			tell application "System Events" to perform action "AXScrollDownByPage" of g
			delay 0.3
		end repeat
	end repeat
	return "no link"
end press_

on back_()
	tell application "System Events" to tell process "Podcasts"
		set w to window 1
		try
			set b to UI element 1 of UI element 2 of w
			if description of b is "Back" then
				perform action "AXPress" of b
				delay 0.4
				return my title_()
			end if
		end try
		set c to entire contents of w
		repeat with e in c
			try
				if role of e is "AXButton" and (description of e) is "Back" then
					perform action "AXPress" of e
					delay 0.4
					return my title_()
				end if
			end try
		end repeat
	end tell
	return "no Back"
end back_

on run argv
	set mode to item 1 of argv
	if mode is "state" then
		tell application "System Events"
			set running_ to exists process "Podcasts"
			set hidden_ to false
			if running_ then set hidden_ to not (visible of process "Podcasts")
			set front_ to name of first process whose frontmost is true
		end tell
		set t to ""
		if running_ then set t to title_()
		return (running_ as text) & linefeed & (hidden_ as text) & linefeed & front_ & linefeed & t
	else if mode is "open" then
		tell application "System Events" to set running_ to exists process "Podcasts"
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
			if t is not "" and t is not t0 then exit repeat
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
