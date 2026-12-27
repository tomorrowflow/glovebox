-- GLB-4.03, GLB-4.04: the only script the sidecar runs against the Contacts application.
-- Run as: osascript contacts_app.applescript mark CARD YEAR MONTH DAY
--      or: osascript contacts_app.applescript member CARD GROUP
--      or: osascript contacts_app.applescript leave CARD GROUP
--      or: osascript contacts_app.applescript identities CARD ITEM...   (n:NUMBER or e:ADDRESS)
--      or: osascript contacts_app.applescript unhint CARD
-- CARD and GROUP are identifiers in the arguments. They are never part of this text, and the
-- script reads nothing of a card and prints nothing but the word ok. `identities` only adds (the
-- application puts a new number first in the list, and the caller does not depend on where);
-- `unhint` removes the related names with exactly the label of the hint and no other.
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
	else if operation is "identities" then
		set identityArgs to items 3 thru -1 of argv
	else if operation is not "member" and operation is not "leave" and operation is not "unhint" then
		error "unknown operation"
	end if
	with timeout of 600 seconds
		tell application "Contacts"
			if operation is "mark" then
				make new custom date at end of custom dates of (person id cardId) with properties {label:"added by Glovebox", value:markDate}
			else if operation is "member" then
				add (person id cardId) to (group id (item 3 of argv))
			else if operation is "leave" then
				remove (person id cardId) from (group id (item 3 of argv))
			else if operation is "identities" then
				repeat with idEntry in identityArgs
					set idText to contents of idEntry
					if idText starts with "n:" then
						make new phone at end of phones of (person id cardId) with properties {label:"other", value:(text 3 thru -1 of idText)}
					else if idText starts with "e:" then
						make new email at end of emails of (person id cardId) with properties {label:"other", value:(text 3 thru -1 of idText)}
					else
						error "unknown identity"
					end if
				end repeat
			else
				delete (every related name of (person id cardId) whose label is "name chosen by sender (Glovebox hint)")
			end if
			save
		end tell
	end timeout
	return "ok"
end run
