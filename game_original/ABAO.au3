HotKeySet("-", "ABAO")
HotKeySet("è", "stop")
HotKeySet("'", "ShowMousePixelColor")
HotKeySet("ì", "GetScreenshot")
HotKeySet("ù", "GetColorFrom")

Local $name = "Ao Oni"

while 1
	GetPixelColor()
WEnd

func x($offset = 0)
	Return WinGetPos($name)[0]+$offset
EndFunc

func y($offset = 0)
	Return WinGetPos($name)[1]+$offset
EndFunc

func MouseX()
	Return MouseGetPos()[0]
EndFunc

func MouseY()
	Return MouseGetPos()[1]
EndFunc

func MouseRelX()
	Return MouseX()-x()
EndFunc

func MouseRelY()
	Return MouseY()-y()
EndFunc

func GetColorAt($x, $y)
	Return PixelGetColor(x($x), y($y), $name)
EndFunc

func GetColorFrom()
	$coords = StringSplit(InputBox("Coordinates", "Insert coordinates...", "Coordinates (x,y)"), ",")
	MsgBox(0, "Color found", $coords[1] & "x" & $coords[2] & "=" & GetColorAt(Int($coords[1]), Int($coords[2])))
EndFunc

func GetMousePixelColor()
	Return PixelGetColor(MouseX(), MouseY())
EndFunc

func ShowMousePixelColor()
	MsgBox(0, "Pixel Color", MouseX() & " " & MouseY() & " " & GetMousePixelColor())
EndFunc

func GetPixelColor()
	if(WinActive($name)) then
		ToolTip(MouseRelX() & " " & MouseRelY() & " " & GetMousePixelColor(), 0, 0)
	EndIf
EndFunc

func WaitUntilColor($x, $y, $color)
	While PixelGetColor($x, $y, $name) <> $color
	WEnd
EndFunc

func WaitWhileColor($x, $y, $color)
	While PixelGetColor($x, $y, $name) == $color
	WEnd
EndFunc

func PressUntilColor($x, $y, $color, $key)
	Send("{"&$key&" down}")
	WaitUntilColor($x, $y, $color)
	Send("{"&$key&" up}")
EndFunc

func PressWhileColor($x, $y, $color, $key)
	Send("{"&$key&" down}")
	WaitWhileColor($x, $y, $color)
	Send("{"&$key&" up}")
EndFunc

func KeepPressingUntilColor($x, $y, $color, $key)
	While PixelGetColor($x, $y, $name) <> $color
		Send($key)
	WEnd
EndFunc

func KeepPressingWhileColor($x, $y, $color, $key)
	While PixelGetColor($x, $y, $name) == $color
		Send($key)
	WEnd
EndFunc

func GetScreenshot()
	Send("#+s")
	Sleep(1000)
	MouseClickDrag("", x(), y(), x(WinGetPos($name)[2]), y(WinGetPos($name)[3]))
EndFunc

func TestBox()
	MsgBox(0, "Test", "Test reached")
EndFunc

func stop()
	;Beep(1000, 1000)
	exit 0
EndFunc

func ABAO()
	;constants
	$buttonColor = 10251776
	$white = 16777215
	
	Opt("PixelCoordMode", 0)
	WinWaitActive($name)
	;menu
	;WaitUntilColor(248, 239, 0)
	WaitWhileColor(248, 239, 0)
	KeepPressingUntilColor(248, 239, 0, "{ENTER}")
	PressWhileColor(7, 29, 0, "q")
	;name TIMER
	PressUntilColor(207, 83, 0, "x")
	KeepPressingWhileColor(287, 183, 0, "{RIGHT}")
	KeepPressingWhileColor(287, 279, 0, "{DOWN}")
	KeepPressingUntilColor(199, 87, 0, "{ENTER}")
	KeepPressingWhileColor(287, 215, 0, "{UP}")
	KeepPressingWhileColor(255, 215, 0, "{LEFT}")
	KeepPressingUntilColor(227, 87, 0, "{ENTER}")
	KeepPressingWhileColor(223, 215, 0, "{LEFT}")
	KeepPressingWhileColor(223, 247, 0, "{DOWN}")
	KeepPressingUntilColor(255, 87, 0, "{ENTER}")
	KeepPressingWhileColor(287, 247, 0, "{RIGHT}")
	KeepPressingWhileColor(287, 183, 0, "{UP}")
	KeepPressingUntilColor(283, 87, 0, "{ENTER}")
	KeepPressingWhileColor(223, 183, 0, "{LEFT}")
	KeepPressingWhileColor(223, 279, 0, "{DOWN}")
	KeepPressingUntilColor(311, 87, 0, "{ENTER}")
	KeepPressingWhileColor(447, 471, 0, "{UP}")
	KeepPressingUntilColor(447, 471, 0, "{ENTER}")
	;intro
	PressUntilColor(215, 286, $buttonColor, "q")
	PressWhileColor(195, 185, 0, "RIGHT")
	;kitchen
	PressUntilColor(211, 216, 0, "UP")
	PressUntilColor(259, 194, 0, "RIGHT")
	KeepPressingWhileColor(39, 305, 0, "{ENTER}")
	PressUntilColor(39, 305, 0, "q")
	WaitWhileColor(39, 305, 0)
	PressUntilColor(39, 305, 0, "q")
	PressUntilColor(206, 190, $buttonColor, "LEFT")
	PressWhileColor(194, 217, 0, "DOWN")
	WaitUntilColor(194, 282, 0)
	PressUntilColor(36, 339, $white, "LEFT")
	PressWhileColor(36, 339, $white, "q")
	WaitUntilColor(36, 339, $white)
	PressWhileColor(36, 339, $white, "q")
	
EndFunc





































