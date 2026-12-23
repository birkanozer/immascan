# Drive check on a Mac

A small program looks at how your Mac treats a CD/DVD drive, so that ImmaScan can read discs there. It takes about 10 minutes, most of it waiting.

**What it does:** it asks the drive for its name, takes the disc out of Finder for a minute or two the ordinary way, reads a little from it (once with a changed speed, which it sets back), and gives it back. It writes nothing to the disc. On the Mac it writes one text file, on the Desktop. That file holds no serial number, no user name, no disc name and no address.
**What it is not:** signed. A signature costs a yearly fee at Apple, so macOS may warn you. What it says is one of the things we want to know.

You need: the Mac, the drive (connected directly, not through a hub, if possible) and a CD or DVD with files on it. No password is needed for steps 1 to 3.

## 1. Get ready

1. Connect the drive. If macOS asks whether the accessory may connect, choose **Allow**.
2. Put the disc in and wait until you see it in Finder.
3. Close Photos, Preview and everything else that may show files from the disc.

## 2. Start it from Terminal

1. Open **Terminal** (Command-Space, type `Terminal`, Enter).
2. Copy these lines, paste them and press Enter:

   ```sh
   mkdir -p ~/immascan-check && cd ~/immascan-check
   curl -fL -o check.zip "LINK"
   ditto -xk check.zip . && open "ImmaScan Drive Check.app"
   ```

3. **Note A:** did macOS show a warning before the program's first window? If yes, what did it say?

## 3. Answer its windows

| You see | Do this |
|---|---|
| "This program asks your CD/DVD drive a few questions" | **Start** |
| macOS: may it use files in your Desktop folder? | **Allow** |
| "Next, the disc leaves Finder" | **Go on**, then wait about 2 minutes. Leave the drive alone. |
| "macOS could not take the disc out of Finder" | Close what uses the disc, then **Go on**. If it does not help: **Leave this out**. |
| "The disc did not come back to Finder" | **OK**, then unplug the drive and connect it again |
| "Which address do you type into the browser" | The address of your ImmaScan, then **OK**. Empty skips it. |
| macOS: may it find devices on your local network? | **Allow** |
| "Did macOS ask whether this program may find devices" | What really happened |
| macOS, upper right corner: may it send notifications? | **Allow** (move the mouse over it if you see no button) |
| "Done, thank you" | **OK** |

If no window comes for more than 5 minutes, look behind the other windows. If there is none, unplug the drive and send the text file as it is.

## 4. Once more, the browser way

This shows what other people will see. Nothing is tested again.

1. Open this address in your browser and let it download: `LINK`
2. In **Downloads**, double-click the zip if there is no "ImmaScan Drive Check" yet, then double-click **ImmaScan Drive Check**.
3. **Note B:** what does macOS say, and which buttons are there? A picture is best (Command-Shift-4, then drag). Choose **Done**, not *Move to Trash*.
4. Open **System Settings > Privacy & Security** and scroll down. **Note C:** is there a line about "ImmaScan Drive Check" with a button **Open Anyway**?
5. If yes, click it. macOS asks once more, and for your login password or Touch ID. That is macOS asking, not our program.
6. When the program's first window opens, choose **Stop**. **Note D:** did it open?

## 5. Send back

1. The text: open **immascan-probe.txt** on your Desktop, press Command-A, Command-C, and paste it into your message.
2. Your notes A, B, C and D.
3. Which drive it is, and whether the disc was one you wrote yourself or a bought one.

## 6. Clean up

Put the folder `immascan-check` in your home folder, the program in Downloads and the text file into the Trash. The name may stay in System Settings under Notifications and Local Network; it does nothing there.
