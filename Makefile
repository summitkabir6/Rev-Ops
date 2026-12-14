.PHONY: install report dry-run brief ask quote reconcile test sample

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

quote:
	./run.sh quote --listing NUO80-PAIR-STAND --dest US

reconcile:
	./run.sh reconcile

test:
	./run.sh test

sample:
	./run.sh sample
