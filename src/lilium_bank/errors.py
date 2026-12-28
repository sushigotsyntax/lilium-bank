
class BankError(Exception):
    def __init__(self,code,message,status=422,reason_code=None):
        super().__init__(message);self.code=code;self.message=message;self.status=status;self.reason_code=reason_code
