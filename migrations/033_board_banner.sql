-- текущая версия связывает один готовый файл с неизменяемым id доски
ALTER TABLE boards ADD COLUMN banner_version uuid;
