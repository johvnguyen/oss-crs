# Use Python 3.12 slim as the base image
FROM python:3.12-slim
COPY ./main.py /main.py
COPY ./pacer.py /pacer.py
COPY ./soft_limit.py /soft_limit.py
COPY ./requirements.txt /requirements.txt

RUN pip install -r /requirements.txt
RUN chmod +x /main.py

CMD ["/main.py"]
