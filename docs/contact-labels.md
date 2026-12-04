# Contact labels: operator guide

An operator label is the name an agent sees for a contact (`sender_label`) or an account (`account_label`); the rules and the reason they are permitted are in the addendum to [ADR 0001](adr/0001-guarantee-and-non-claims.md). You set them on the gate host, never through MCP.

```sh
glovebox label add --contact ella@example.test --label "Ella"   # one contact, typed by hand
glovebox label remove --contact ella@example.test
glovebox label list
glovebox account label NAME "Work mail"                          # an account (--clear removes it)
```

## Importing labels from an address book

`glovebox label import FILE.vcf` fills contact labels from a vCard file you exported yourself. It is a one-time import that you run and confirm, not a link to an address book: nothing is read from the address book afterwards, and the gate never talks to iCloud.

1. **Export a selection.** On icloud.com/contacts, or in Contacts.app, select a group or the contacts you want named (not the whole book), then *Export vCard*. You get one `.vcf` file with one card per contact.
2. **Import it on the gate host.**

   ```sh
   glovebox label import contacts.vcf
   ```

   The command prints the plan and writes nothing yet. Each line is a contact key, the label and what would happen: `new`, `relabel (old → new)` or `same`. Entries it skipped follow, each with the reason. Answer `y` to write the plan; anything else, or no answer, writes nothing and exits 1. `--yes` skips the question.
3. **Check** with `glovebox label list`, then **delete the exported file**: it holds your contacts' addresses and numbers, and the gate has no further use for it.

What is read: vCard 3.0 and 4.0 (what iCloud writes). Per card, the display name (`FN`, else the given and family name of `N`) and every `EMAIL` and `TEL`; everything else (photos, notes, addresses, birthdays) is read past and never stored. A card with another version, or with no `END:VCARD` line, is skipped.

How each is keyed:

- **Mail addresses** get the same canonical key as `label add`, so `Ella@Example.test` and `ella@example.test` are one contact.
- **Phone numbers** become E.164 (`+491701234567`; spaces, dashes, brackets, a `(0)` after the country code and a `tel:` URI wrapper are dropped), the key the iMessage and Signal sources use for their senders. A number without a country code is skipped and listed: no default country is assumed. Fix the number in the address book and export again, or label it with `label add`.
- A **WhatsApp** contact is keyed by its messenger ID (`4915…@s.whatsapp.net`), which a vCard does not carry: the number labels the iMessage and Signal senders only. Type the ID with `label add`.

What is skipped, with the reason shown:

- a name that is not a valid label (over 40 characters, a space at either end, or a character outside letters, digits, space and `.`, `_`, `-`, `'`). The name is taken as the card spells it and never trimmed or rewritten; label that contact by hand with `label add`;
- a card with no name, or with no usable address or number;
- a number without a country code, and a value that is no address or number (an address with an empty name or domain part, such as `ella@` or `@example.test`, or with a bracketed value that is not an IP address, such as `ella@[192.0.2.999]`, is not an address);
- an address or number that appears in cards with different names (`Mom` and `Dad` sharing a landline): it is labeled for none of them, since either name would be a guess.

An import never removes a label. A contact that is already labeled is shown as `same` or `relabel` and replaced only if you confirm. The write is one transaction: all of it or none.
