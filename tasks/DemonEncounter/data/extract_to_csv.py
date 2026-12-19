# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import re
import csv
import pandas as pd

from utils import remove_symbols

class Extracter:
    def __init__(self, data_file: str='data.csv'):
        self.data_file = data_file
        self.df = pd.read_csv(self.data_file)

    @staticmethod
    def parse_one(self, value):
        # 分隔符为 4 个以上连字符，前可带问号；贪婪匹配取最后一个分隔符
        result = re.search(r"(.*)？?-{4,}(.*)", value)
        if result:
            return result[1], result[2]
        return None, None


    def xlsx2csv(self, input_file: str='data.xlsx'):
        """
        将xlsx文件的数据添加到csv文件
        :param input_file:
        :return:
        """
        df_source = pd.read_excel(input_file, usecols='A')
        for index, row in df_source.iterrows():
            item_value = row.iloc[0]
            question, answer = self.parse_one(item_value)
            if question is None and answer is None:
                continue
            if len(question) < 3:
                continue
            # print(index, question, answer)
            # 非常重要，去除标点符号
            question = remove_symbols(question)
            answer = remove_symbols(answer)
            if self.appear_in_df(question, answer):
                continue
            print('New', index, question, answer)
            self.df.loc[len(self.df)] = [question, answer]
            self._register_qa(question, answer)
        self.df.to_csv(self.data_file, index=False, encoding='utf-8-sig')

    def appear_in_df(self, question: str, answer: str) -> bool:
        if not hasattr(self, '_qa_set'):
            self._qa_set = set(zip(self.df['question'], self.df['answer']))
        return (question, answer) in self._qa_set

    def _register_qa(self, question: str, answer: str) -> None:
        if hasattr(self, '_qa_set'):
            self._qa_set.add((question, answer))

    def clear_symbols(self):
        # iterrows() 返回的是行副本，逐行赋值不会可靠写回 DataFrame
        self.df['question'] = self.df['question'].map(remove_symbols)
        self.df['answer'] = self.df['answer'].map(remove_symbols)
        self.df.to_csv(self.data_file, index=False, encoding='utf-8-sig')




if __name__ == "__main__":
    Extracter().xlsx2csv()








