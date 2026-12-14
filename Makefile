.PHONY: install report dry-run brief ask reconcile test sample

install:
	python -m pip install -e ".[test,agent]"

report:
	./run.sh report

dry-run:
	./run.sh report --dry-run

brief:
	./run.sh report --explain

# make ask Q="Why is there a refund variance?"
ask:
	./run.sh ask "$(Q)"

reconcile:
	./run.sh reconcile

test:
	./run.sh test

sample:
	./run.sh sample
