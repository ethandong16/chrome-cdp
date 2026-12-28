# Run bash scripts/render-demo.sh to record each scene in a private directory.
Output terminal.gif
Output frames/
Output transcript.ascii
Require chrome-cdp
Set Shell bash
Set Width 944
Set Height 600
Set FontSize 20
Set FontFamily "JetBrainsMono NF"
Set Theme { "name":"Graphite", "background":"#101827", "foreground":"#dde6f6", "cursor":"#84b8ff" }
Set Padding 18
Set WindowBar Colorful
Set WindowBarSize 34
Set Framerate 25
Set TypingSpeed 36ms
Set CursorBlink false
Set WaitTimeout 20s

Hide
Type@1ms "source prompt.sh && clear"
Enter
Wait+Line /^\$ *$/
Show
Source steps.tape
