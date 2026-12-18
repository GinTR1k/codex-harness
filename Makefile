# При ошибке заканчиваем остальные независимые проверки и возвращаем сбой.
MAKEFLAGS += -k
.PHONY: check check-python check-node
check: check-python check-node

check-node:
	node --test tests/*.mjs

modules := $(notdir $(wildcard tests/test*.py))
# У пакетов может быть свой load_tests. Сохраняем полное обнаружение unittest.
ifneq ($(wildcard tests/*/__init__.py),)
check-python:
	python3 -B -m unittest discover -s tests
else
.PHONY: $(modules)
check-python: $(modules)
$(modules):
	python3 -B -m unittest discover -s tests -p '$@'
endif
