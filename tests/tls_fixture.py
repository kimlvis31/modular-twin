"""Issue short-lived loopback credentials inside a caller-owned test directory."""
import os
import subprocess


def issue_certificates(temp):
    def ssl(*cmd):
        subprocess.run([os.environ["MT_OPENSSL"],*cmd],cwd=temp,check=True,
                       stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
    ssl("req","-x509","-newkey","rsa:2048","-nodes","-days","1","-subj","/CN=temporary-test",
        "-addext","basicConstraints=critical,CA:TRUE","-addext","keyUsage=critical,keyCertSign,cRLSign",
        "-keyout","ca.key","-out","ca.pem")
    for host,usage in (("localhost","serverAuth"),("controller","clientAuth")):
        ssl("req","-newkey","rsa:2048","-nodes","-subj","/CN="+host,
            "-out",host+".csr","-keyout",host+".key")
        (temp/"ext").write_text("subjectAltName=DNS:"+host+"\nextendedKeyUsage="+usage+
            "\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n")
        ssl("x509","-req","-days","1","-in",host+".csr","-CA","ca.pem","-CAkey","ca.key",
            "-CAcreateserial","-extfile","ext","-out",host+".pem")


# Run the real controller, worker and protocol in subprocesses without a MATLAB license.
# Keep the fixed radio response entirely inside the test process.
TEST_CLIENT = ("-c", "import sys,contextlib; sys.path.insert(0,'src'); import main; "
               "main.ranging=lambda *a:contextlib.nullcontext(lambda *p:(4.,250040,0,0,13.34)); "
               "main.main()")
