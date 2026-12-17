Output assets/demo.gif
Set Shell "bash"
Set FontSize 14
Set Width 960
Set Height 540
Set Theme "Catppuccin Mocha"
Set TypingSpeed 35ms

Hide
Type "export PROMPT_COMMAND='' PS1='$ '"
Enter
Type "clear"
Enter
Show

Type "python3 -I -B src/review_eval_case.py --cases-root cases cases/sample-0001.json"
Enter
Sleep 1.5s

Type "python3 -I -B -m unittest discover -s tests -p 'test_*.py'"
Enter
Sleep 3.5s
