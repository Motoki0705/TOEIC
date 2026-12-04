"""`python -m toeic ...`（PC の起動時の起動で使う。Windows では pythonw.exe -m toeic で黒い画面を出さない）。"""

from toeic.cli import app

app(prog_name="toeic")
