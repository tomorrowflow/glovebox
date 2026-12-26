-- GLB-4.03: the only script the sidecar runs against the Contacts application.
-- Run as: osascript contacts_app.applescript mark CARD YEAR MONTH DAY
--      or: osascript contacts_app.applescript member CARD GROUP
-- CARD and GROUP are identifiers in the arguments. They are never part of this text, and the
-- script reads nothing of a card and prints nothing but the word ok.
on run argv
	set operation to item 1 of argv
	set cardId to item 2 of argv
	if operation is "mark" then
		set markDate to current date
		set day of markDate to 1
		set year of markDate to (item 3 of argv as integer)
		set month of markDate to (item 4 of argv as integer)
		set day of markDate to (item 5 of argv as integer)
		set time of markDate to 43200
	else if operation is not "member" then
		error "unknown operation"
	end if
	with timeout of 600 seconds
		tell application "Contacts"
			if operation is "mark" then
				make new custom date at end of custom dates of (person id cardId) with properties {label:"added by Glovebox", value:markDate}
			else
				add (person id cardId) to (group id (item 3 of argv))
			end if
			save
		end tell
	end timeout
	return "ok"
end run
